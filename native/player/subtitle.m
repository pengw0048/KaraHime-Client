// Use the full subtitle viewport only for explicitly marked KaraHime tracks.
#include "vendor/libass-0.17.5/ass_types.h"
#include <dlfcn.h>
#include <pthread.h>
#include <stdlib.h>
#include <string.h>

typedef struct ass_image ASS_Image;
typedef ASS_Image *(*KHRenderFunction)(ASS_Renderer *, ASS_Track *, long long, int *);
typedef void (*KHMarginFunction)(ASS_Renderer *, int, int, int, int);
typedef void (*KHDoneFunction)(ASS_Renderer *);
typedef int (*KHVersionFunction)(void);

extern ASS_Image *ass_render_frame(ASS_Renderer *, ASS_Track *, long long, int *)
    __attribute__((weak_import));
extern void ass_set_margins(ASS_Renderer *, int, int, int, int) __attribute__((weak_import));
extern void ass_renderer_done(ASS_Renderer *) __attribute__((weak_import));

static ASS_Image *KHRenderFrame(ASS_Renderer *, ASS_Track *, long long, int *);
static void KHSetRequestedMargins(ASS_Renderer *, int, int, int, int);
static void KHRendererDone(ASS_Renderer *);
static KHRenderFunction KHOriginalRender;
static KHMarginFunction KHSetMargins;
static KHDoneFunction KHOriginalDone;
static int KHKnownABI;
static pthread_once_t KHResolveOnce = PTHREAD_ONCE_INIT;
typedef struct KHRendererMargins {
    ASS_Renderer *renderer;
    int t, b, l, r, overridden;
    struct KHRendererMargins *next;
} KHRendererMargins;
static KHRendererMargins *KHMargins;
static pthread_mutex_t KHMarginLock = PTHREAD_MUTEX_INITIALIZER;

static void KHResolveFunctions(void) {
    // RTLD_NEXT skips this interposing image, preserving libass's real renderer.
    KHOriginalRender = (KHRenderFunction)dlsym(RTLD_NEXT, "ass_render_frame");
    if (!KHOriginalRender || KHOriginalRender == KHRenderFrame)
        KHOriginalRender = ass_render_frame;
    if (KHOriginalRender == KHRenderFrame) KHOriginalRender = NULL;
    // RTLD_NEXT can omit symbols outside this image's dependency graph. Bind
    // the non-interposed helpers to the already loaded original render image.
    Dl_info image = {0};
    if (!KHOriginalRender || !dladdr((const void *)KHOriginalRender, &image) || !image.dli_fname) return;
    void *library = dlopen(image.dli_fname, RTLD_LAZY | RTLD_LOCAL | RTLD_NOLOAD);
    if (!library) return;
    KHSetMargins = (KHMarginFunction)dlsym(library, "ass_set_margins");
    if (KHSetMargins == KHSetRequestedMargins) KHSetMargins = ass_set_margins;
    if (KHSetMargins == KHSetRequestedMargins) KHSetMargins = NULL;
    KHOriginalDone = (KHDoneFunction)dlsym(library, "ass_renderer_done");
    if (KHOriginalDone == KHRendererDone) KHOriginalDone = ass_renderer_done;
    if (KHOriginalDone == KHRendererDone) KHOriginalDone = NULL;
    KHVersionFunction version = (KHVersionFunction)dlsym(library, "ass_library_version");
    // These releases have identical public ASS_Track/Style/Event layouts.
    int abi = version ? version() : 0;
    KHKnownABI = (abi == 0x01704000 || abi == 0x01705000) && KHSetMargins;
    dlclose(library);
}

static void KHSetRequestedMargins(ASS_Renderer *renderer, int t, int b, int l, int r) {
    pthread_once(&KHResolveOnce, KHResolveFunctions);
    if (!KHSetMargins) return;
    if (KHKnownABI) {
        pthread_mutex_lock(&KHMarginLock);
        KHRendererMargins *entry = KHMargins;
        while (entry && entry->renderer != renderer) entry = entry->next;
        if (!entry) {
            entry = calloc(1, sizeof(*entry));
            if (entry) { entry->renderer = renderer; entry->next = KHMargins; KHMargins = entry; }
        }
        if (entry) { entry->t = t; entry->b = b; entry->l = l; entry->r = r; entry->overridden = 0; }
        pthread_mutex_unlock(&KHMarginLock);
    }
    KHSetMargins(renderer, t, b, l, r);
}

static void KHRendererDone(ASS_Renderer *renderer) {
    pthread_once(&KHResolveOnce, KHResolveFunctions);
    pthread_mutex_lock(&KHMarginLock);
    KHRendererMargins **entry = &KHMargins;
    while (*entry && (*entry)->renderer != renderer) entry = &(*entry)->next;
    if (*entry) { KHRendererMargins *removed = *entry; *entry = removed->next; free(removed); }
    pthread_mutex_unlock(&KHMarginLock);
    if (KHOriginalDone) KHOriginalDone(renderer);
}

static int KHMarkedTrack(const ASS_Track *track) {
    if (!track || !track->styles || track->n_styles <= 0 || track->n_styles > track->max_styles
            || track->n_events < 0 || track->n_events > track->max_events
            || (track->n_events && !track->events)) return 0;
    int marker = -1;
    for (int i = 0; i < track->n_styles; ++i) {
        if (!track->styles[i].Name || strcmp(track->styles[i].Name, "KaraHimeViewportMarker")) continue;
        if (marker >= 0) return 0;
        marker = i;
    }
    if (marker < 0) return 0;
    for (int i = 0; i < track->n_events; ++i)
        if (track->events[i].Style == marker) return 0;
    return 1;
}

static ASS_Image *KHRenderFrame(ASS_Renderer *renderer, ASS_Track *track, long long now, int *changed) {
    pthread_once(&KHResolveOnce, KHResolveFunctions);
    if (!KHOriginalRender) return NULL;
    if (KHKnownABI) {
        int marked = KHMarkedTrack(track), apply = 0, t = 0, b = 0, l = 0, r = 0;
        pthread_mutex_lock(&KHMarginLock);
        for (KHRendererMargins *entry = KHMargins; entry; entry = entry->next) {
            if (entry->renderer != renderer) continue;
            if (marked) { entry->overridden = 1; apply = 1; }
            else if (entry->overridden) {
                t = entry->t; b = entry->b; l = entry->l; r = entry->r;
                entry->overridden = 0; apply = 1;
            }
            break;
        }
        pthread_mutex_unlock(&KHMarginLock);
        if (apply) KHSetMargins(renderer, t, b, l, r);
    }
    return KHOriginalRender(renderer, track, now, changed);
}

// dyld interposing is process-local. The weak symbol also permits standalone
// launcher builds before the bundled mpv/libass runtime has been installed.
__attribute__((used, section("__DATA,__interpose")))
static const struct { const void *replacement; const void *replacee; } KHAssInterpose[] = {
    { (const void *)KHRenderFrame, (const void *)ass_render_frame },
    { (const void *)KHSetRequestedMargins, (const void *)ass_set_margins },
    { (const void *)KHRendererDone, (const void *)ass_renderer_done }
};
