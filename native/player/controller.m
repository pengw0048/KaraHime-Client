// Embed the shared controller without replacing the owning mpv renderer/window.
#import <Cocoa/Cocoa.h>
#import <WebKit/WebKit.h>
#import <QuartzCore/QuartzCore.h>
#import <Carbon/Carbon.h>
#import <MediaPlayer/MediaPlayer.h>
#import <AVFoundation/AVFoundation.h>
#import <CoreAudio/CoreAudio.h>
#import "audio_output.h"
#import <AudioToolbox/AudioToolbox.h>
#include <mach/mach_time.h>
#import <objc/runtime.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

@class KHPresentation;
static const CGFloat KHToolbarWidth = 8 + 6 * 48;
static KHPresentation *KHPresenter;
static NSRect (*KHOriginalFramePixel)(id, SEL);
static BOOL (*KHOriginalWindowShouldClose)(id, SEL, NSWindow *);
static void (*KHOriginalSendEvent)(id, SEL, NSEvent *);
static void (*KHAppKitSendEvent)(id, SEL, NSEvent *);

static NSDictionary *KHDictionary(id value) { return [value isKindOfClass:NSDictionary.class] ? value : @{}; }
static NSString *KHString(id value) { return [value isKindOfClass:NSString.class] ? value : @""; }
static BOOL KHNumber(id value) { return [value isKindOfClass:NSNumber.class] && isfinite([value doubleValue]); }
static BOOL KHInterfaceEnglish;
static void KHRefreshLanguage(void) {
    NSString *root = NSProcessInfo.processInfo.environment[@"KARAHIME_PROJECT_ROOT"];
    NSString *path = [root stringByAppendingPathComponent:@"data/app-preferences.json"];
    NSData *data = path ? [NSData dataWithContentsOfFile:path] : nil;
    NSDictionary *preferences = data.length <= 16384 && data.length > 0
        ? KHDictionary([NSJSONSerialization JSONObjectWithData:data options:0 error:nil]) : @{};
    KHInterfaceEnglish = [preferences[@"language"] isEqual:@"en"];
}
// Only the packaged app's managed workspace can be reset; the owner launcher checks again.
static BOOL KHLocalResetAvailable(void) {
    NSString *root = NSProcessInfo.processInfo.environment[@"KARAHIME_PROJECT_ROOT"];
    NSString *workspace = [NSHomeDirectory() stringByAppendingPathComponent:@"Library/Application Support/KaraHime/Commercial"];
    NSDictionary *attributes = [[NSFileManager defaultManager] attributesOfItemAtPath:workspace error:nil];
    return root.length && [attributes[NSFileType] isEqual:NSFileTypeDirectory]
        && [root.stringByResolvingSymlinksInPath.stringByStandardizingPath
            isEqualToString:workspace.stringByResolvingSymlinksInPath.stringByStandardizingPath];
}
static NSString *KHLocalized(NSString *chinese, NSString *english) {
    return KHInterfaceEnglish ? english : chinese;
}
static NSArray<NSString *> *KHAvailableVocalModes(NSDictionary *player) {
    id advertised = player[@"available_vocal_modes"];
    if (![advertised isKindOfClass:NSArray.class]) return @[@"original", @"instrumental"];
    NSMutableArray<NSString *> *modes = [NSMutableArray array];
    for (id mode in advertised) {
        if ([@[@"original", @"pure_instrumental", @"instrumental"] containsObject:mode] && ![modes containsObject:mode])
            [modes addObject:mode];
    }
    return modes;
}
static NSString *KHAccompanimentMode(NSDictionary *player) {
    NSArray<NSString *> *modes = KHAvailableVocalModes(player);
    if ([modes containsObject:@"instrumental"]) return @"instrumental";
    return [modes containsObject:@"pure_instrumental"] ? @"pure_instrumental" : @"";
}
static NSString *KHNextVocalMode(NSDictionary *player) {
    return [KHString(player[@"vocal_mode"]) isEqualToString:@"original"] ? KHAccompanimentMode(player) : @"original";
}
static NSString *KHVocalModeLabel(NSString *mode) {
    return [mode isEqualToString:@"original"] ? KHLocalized(@"原唱", @"Original vocals") : KHLocalized(@"伴奏", @"Instrumental");
}
static NSString *KHVocalModeSymbol(NSString *mode) {
    return [mode isEqualToString:@"original"] ? @"person.fill" : @"music.note";
}
static NSString *KHPlaybackIdentity(NSDictionary *state) {
    NSDictionary *current = KHDictionary(state[@"current"]);
    if (KHNumber(current[@"id"])) return [NSString stringWithFormat:@"song:%@", current[@"id"]];
    NSDictionary *idle = KHDictionary(state[@"idle_preview"]);
    NSString *key = KHString(idle[@"asset_key"]), *playback = KHString(idle[@"playback_id"]);
    return key.length && playback.length ? [NSString stringWithFormat:@"idle:%@:%@", key, playback] : @"";
}

static NSDictionary *KHReadPrivate(NSString *path) {
    int file = open(path.fileSystemRepresentation, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (file < 0) return @{};
    struct stat info;
    if (fstat(file, &info) || !S_ISREG(info.st_mode) || info.st_uid != geteuid()
            || (info.st_mode & 077) || info.st_size < 2 || info.st_size > 4096) { close(file); return @{}; }
    NSMutableData *data = [NSMutableData dataWithLength:(NSUInteger)info.st_size];
    ssize_t bytes = read(file, data.mutableBytes, data.length);
    close(file);
    if (bytes != (ssize_t)data.length) return @{};
    return KHDictionary([NSJSONSerialization JSONObjectWithData:data options:0 error:nil]);
}

static void KHWritePrivate(NSString *path, NSDictionary *document) {
    NSData *data = [NSJSONSerialization dataWithJSONObject:document options:NSJSONWritingSortedKeys error:nil];
    if (!data || ![path hasPrefix:@"/"]) return;
    NSString *temporary = [path stringByAppendingFormat:@".%@.tmp", NSUUID.UUID.UUIDString];
    int file = open(temporary.fileSystemRepresentation, O_WRONLY|O_CREAT|O_EXCL|O_CLOEXEC|O_NOFOLLOW, 0600);
    if (file < 0) return;
    BOOL written = write(file, data.bytes, data.length) == (ssize_t)data.length;
    close(file);
    if (written) rename(temporary.fileSystemRepresentation, path.fileSystemRepresentation);
    unlink(temporary.fileSystemRepresentation);
}

@interface KHPanelView : NSView
@end
@implementation KHPanelView
- (BOOL)isFlipped { return YES; }
@end

// The learn metronome and melody: ticks and note tones on the same CoreAudio device as mpv, scheduled at host
// times the page asks for.
@interface KHMetronome : NSObject {
    NSUInteger _keyStarts[128];  // starts of each key so far, read and written on noteQueue only
}
@property AVAudioEngine *engine;
@property AVAudioPlayerNode *player;
@property AVAudioUnitSampler *voice;
@property NSUInteger generation;
@property dispatch_queue_t noteQueue;
@property AVAudioPCMBuffer *high;
@property AVAudioPCMBuffer *low;
@property NSString *device;
- (void)tickIn:(double)delay accent:(BOOL)accent device:(NSString *)uid;
- (void)noteIn:(double)delay duration:(double)duration midi:(double)midi volume:(double)volume device:(NSString *)uid;
- (void)silence;
- (void)stop;
@end
// The macOS 27 SDK deprecates connect/play for error-returning forms that macOS 15, the deployment target, lacks.
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
@implementation KHMetronome
static AudioDeviceID KHDeviceForUID(NSString *uid) {
    if (!uid.length || [uid isEqualToString:@"auto"]) return kAudioObjectUnknown;
    AudioObjectPropertyAddress address = {kAudioHardwarePropertyTranslateUIDToDevice, kAudioObjectPropertyScopeGlobal,
                                          kAudioObjectPropertyElementMain};
    CFStringRef value = (__bridge CFStringRef)uid;
    AudioDeviceID device = kAudioObjectUnknown;
    UInt32 size = sizeof(device);
    if (AudioObjectGetPropertyData(kAudioObjectSystemObject, &address, sizeof(value), &value, &size, &device) != noErr)
        return kAudioObjectUnknown;
    return device;
}
- (AVAudioPCMBuffer *)tone:(double)frequency format:(AVAudioFormat *)format {
    AVAudioFrameCount length = (AVAudioFrameCount)(0.035 * format.sampleRate);
    AVAudioPCMBuffer *buffer = [[AVAudioPCMBuffer alloc] initWithPCMFormat:format frameCapacity:length];
    buffer.frameLength = length;
    for (AVAudioChannelCount channel = 0; channel < format.channelCount; channel++)
        for (AVAudioFrameCount i = 0; i < length; i++)
            buffer.floatChannelData[channel][i] = 0.3f * expf(-(float)i / (0.006f * (float)format.sampleRate))
                * sinf((float)(2 * M_PI * frequency * i / format.sampleRate));
    return buffer;
}
- (BOOL)prepare:(NSString *)uid {
    NSString *wanted = uid ?: @"";
    if (self.engine.isRunning && [self.device isEqualToString:wanted]) return YES;
    [self stop];
    AVAudioEngine *engine = [AVAudioEngine new];
    AudioDeviceID device = KHDeviceForUID(uid);
    if (device != kAudioObjectUnknown) {
        AudioUnit unit = engine.outputNode.audioUnit;
        if (!unit || AudioUnitSetProperty(unit, kAudioOutputUnitProperty_CurrentDevice, kAudioUnitScope_Global, 0,
                                          &device, sizeof(device)) != noErr) return NO;
    }
    double rate = [engine.outputNode outputFormatForBus:0].sampleRate;
    AVAudioFormat *format = [[AVAudioFormat alloc] initStandardFormatWithSampleRate:rate > 0 ? rate : 48000 channels:2];
    AVAudioPlayerNode *player = [AVAudioPlayerNode new];
    AVAudioUnitSampler *voice = [AVAudioUnitSampler new];
    [engine attachNode:player];
    [engine attachNode:voice];
    [engine connect:player to:engine.mainMixerNode format:format];
    [engine connect:voice to:engine.mainMixerNode format:nil];
    NSError *error = nil;
    if (![engine startAndReturnError:&error]) return NO;
    // The melody uses the General MIDI piano of the instrument bank macOS ships.
    NSURL *bank = [NSURL fileURLWithPath:@"/System/Library/Components/CoreAudio.component/Contents/Resources/gs_instruments.dls"];
    if (![voice loadSoundBankInstrumentAtURL:bank program:0 bankMSB:kAUSampler_DefaultMelodicBankMSB
                                     bankLSB:kAUSampler_DefaultBankLSB error:&error]) voice = nil;
    [player play];
    self.engine = engine; self.player = player; self.voice = voice; self.device = wanted;
    self.high = [self tone:1600 format:format]; self.low = [self tone:1100 format:format];
    return YES;
}
- (AVAudioTime *)timeIn:(double)delay {
    double seconds = MAX(0, delay - self.engine.outputNode.presentationLatency);
    mach_timebase_info_data_t base;
    mach_timebase_info(&base);
    return [AVAudioTime timeWithHostTime:mach_absolute_time() + (uint64_t)(seconds * 1e9 * base.denom / base.numer)];
}
- (void)tickIn:(double)delay accent:(BOOL)accent device:(NSString *)uid {
    if (![self prepare:uid]) return;
    [self.player scheduleBuffer:accent ? self.high : self.low atTime:[self timeIn:delay] options:0 completionHandler:nil];
}
// Notes start and stop on a timer at the asked times; the song's tuning is the sampler's fine tuning.
- (void)noteIn:(double)delay duration:(double)duration midi:(double)midi volume:(double)volume device:(NSString *)uid {
    if (![self prepare:uid] || !self.voice) return;
    uint8_t key = (uint8_t)MIN(127, MAX(0, lround(midi)));
    AVAudioUnitSampler *voice = self.voice;
    voice.globalTuning = (float)((midi - key) * 100);
    voice.overallGain = (float)MIN(12.0, MAX(-40.0, 20 * log10(volume)));  // the step's volume, 1 = 0 dB
    NSUInteger generation = self.generation;
    double lead = MAX(0, delay - self.engine.outputNode.presentationLatency);
    __weak KHMetronome *weakSelf = self;
    if (!self.noteQueue) self.noteQueue = dispatch_queue_create("space.karahime.melody",
        dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, QOS_CLASS_USER_INTERACTIVE, 0));
    dispatch_queue_t queue = self.noteQueue;
    __block NSUInteger started = 0;  // which start of this key this note is; 0 when it never started
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(lead * NSEC_PER_SEC)), queue, ^{
        KHMetronome *strong = weakSelf;
        if (!strong || strong.generation != generation) return;
        started = ++strong->_keyStarts[key];
        [voice startNote:key withVelocity:112 onChannel:0];
    });
    // Released just before the next note; a later start of the same key owns it, so this release is skipped.
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)((lead + MAX(0.02, duration - 0.02)) * NSEC_PER_SEC)), queue, ^{
        KHMetronome *strong = weakSelf;
        if (started && (!strong || strong->_keyStarts[key] == started)) [voice stopNote:key onChannel:0];
    });
}
- (void)silence {
    self.generation += 1;  // drops notes not started yet
    [self.voice sendController:123 withValue:0 onChannel:0];  // all notes off
}
- (void)stop {
    [self silence];
    [self.player stop];
    [self.engine stop];
    self.engine = nil; self.player = nil; self.voice = nil; self.device = nil;
}
@end
#pragma clang diagnostic pop

// Draws the scoring lane and learning sheet over the video. Clicks reach mpv and the toolbar below,
// except in learn mode, when the page has its own controls.
@interface KHStageView : WKWebView
@property BOOL interactive;
@end
@implementation KHStageView
- (NSView *)hitTest:(NSPoint)point { return self.interactive ? [super hitTest:point] : nil; }
- (BOOL)acceptsFirstMouse:(NSEvent *)event { (void)event; return YES; }
@end

@interface KHControlButton : NSButton
@end
@implementation KHControlButton
- (BOOL)acceptsFirstMouse:(NSEvent *)event { (void)event; return YES; }
- (void)mouseDown:(NSEvent *)event { if (event.clickCount > 1) return; [super mouseDown:event]; }
@end

@interface KHPresentation : NSObject <NSSplitViewDelegate, NSWindowDelegate, WKNavigationDelegate, WKScriptMessageHandler>
@property NSURL *url;
@property NSString *commandPath;
@property NSString *statusPath;
@property NSString *mode;
@property NSWindow *window;
@property NSView *original;
@property NSView *renderer;
@property NSView *combinedContent;
@property NSView *playerTitlebar;
@property NSArray<NSView *> *titlebarViews;
@property BOOL updatingTitlebar;
@property NSSplitView *split;
@property KHPanelView *panel;
@property WKWebView *web;
@property KHStageView *stage;
@property CGFloat stageInset;
@property KHMetronome *metronome;
@property NSDate *controllerRetryAt;
@property NSDate *stageRetryAt;
@property NSString *reportedMode;
@property NSVisualEffectView *toolbar;
@property NSMutableDictionary<NSString *, NSButton *> *buttons;
@property NSMutableDictionary<NSString *, NSDictionary *> *pendingControls;
@property NSURLSession *session;
@property NSTimer *timer;
@property NSDictionary *state;
@property NSDictionary *lastStatus;
@property NSSize originalMinimum;
@property BOOL attached;
@property BOOL everAttached;
@property BOOL splitFrameRestored;
@property BOOL hovered;
@property NSTimeInterval lastToolbarMotion;
@property BOOL busy;
@property BOOL reading;
@property BOOL arranging;
@property NSUInteger tickCount;
@property BOOL lifecycleInstalled;
@property BOOL quitRequested;
@property BOOL openingOwner;
- (void)tick;
- (void)applyMode:(NSString *)mode;
- (void)layoutPanel;
- (void)layoutPresentation;
- (void)watchTitlebar;
- (void)showSharedTitlebar;
- (void)writeStatus;
- (void)reportPresentation;
- (void)presentationCommand:(NSNotification *)notification;
- (void)installLifecycle;
- (void)installInput;
- (void)installMediaControls;
- (void)mediaControl:(NSString *)action;
- (void)watchQuitMenu:(NSMenu *)menu;
- (void)showPlayerWindow;
- (void)mouseMoved:(NSEvent *)event;
- (void)requestQuit;
- (void)postQuitRequest;
- (NSURL *)ownerApplicationURL;
- (BOOL)ownerIsRunning;
- (void)reopenOwner;
@end

static NSRect KHVideoFramePixel(id window, SEL selector) {
    if (window == KHPresenter.window && KHPresenter.attached && KHPresenter.renderer)
        return [KHPresenter.renderer convertRectToBacking:KHPresenter.renderer.bounds];
    return KHOriginalFramePixel(window, selector);
}

static BOOL KHWindowShouldClose(id delegate, SEL selector, NSWindow *window) {
    if (KHPresenter && window == KHPresenter.window) {
        [window orderOut:nil];
        return NO;
    }
    return KHOriginalWindowShouldClose(delegate, selector, window);
}

static void KHSendEvent(id application, SEL selector, NSEvent *event) {
    // mpv's Application consumes keys before AppKit can reach the embedded
    // WebView, even with input-default-bindings/input-vo-keyboard disabled.
    if (event.type == NSEventTypeKeyDown || event.type == NSEventTypeKeyUp)
        KHAppKitSendEvent(application, selector, event);
    else
        KHOriginalSendEvent(application, selector, event);
}

@implementation KHPresentation
- (BOOL)fullscreen {
    if (self.window.styleMask & NSWindowStyleMaskFullScreen) return YES;
    return !(self.window.styleMask & NSWindowStyleMaskTitled) && self.window.screen
        && NSEqualRects(self.window.frame, self.window.screen.frame);
}

- (void)request:(NSString *)path body:(NSDictionary *)body completion:(void (^)(NSDictionary *))completion {
    NSURL *url = [NSURL URLWithString:path relativeToURL:self.url].absoluteURL;
    NSMutableURLRequest *request = [NSMutableURLRequest requestWithURL:url];
    request.timeoutInterval = 8;
    request.cachePolicy = NSURLRequestReloadIgnoringLocalCacheData;
    if (body) {
        request.HTTPMethod = @"POST";
        [request setValue:@"application/json" forHTTPHeaderField:@"Content-Type"];
        request.HTTPBody = [NSJSONSerialization dataWithJSONObject:body options:0 error:nil];
    }
    [[self.session dataTaskWithRequest:request completionHandler:^(NSData *data, NSURLResponse *response, NSError *error) {
        NSDictionary *result = nil;
        if (!error && [(NSHTTPURLResponse *)response statusCode] == 200 && data) {
            id value = [NSJSONSerialization JSONObjectWithData:data options:0 error:nil];
            if ([value isKindOfClass:NSDictionary.class]) result = value;
        }
        dispatch_async(dispatch_get_main_queue(), ^{ completion(result); });
    }] resume];
}

- (void)notifyVideoResize {
    id<NSWindowDelegate> delegate = self.window.delegate;
    if ([delegate respondsToSelector:@selector(windowDidResize:)])
        [delegate windowDidResize:[NSNotification notificationWithName:NSWindowDidResizeNotification object:self.window]];
}

- (void)discoverWindow {
    for (NSWindow *window in NSApp.windows) {
        if (![NSStringFromClass(window.class) hasSuffix:@".Window"]) continue;
        for (NSView *view in window.contentView.subviews) {
            if (![view.layer isKindOfClass:CAMetalLayer.class]) continue;
            self.window = window;
            [self installLifecycle];
            self.original = window.contentView;
            self.renderer = view;
            for (NSView *child in self.original.subviews)
                if ([NSStringFromClass(child.class) hasSuffix:@".TitleBar"]) self.playerTitlebar = child;
            [self watchTitlebar];
            self.originalMinimum = window.minSize;
            Method getter = class_getInstanceMethod(window.class, NSSelectorFromString(@"framePixel"));
            if (!getter) return;
            if (!KHOriginalFramePixel) {
                KHOriginalFramePixel = (NSRect (*)(id, SEL))method_getImplementation(getter);
                method_setImplementation(getter, (IMP)KHVideoFramePixel);
            }
            [self.original addTrackingArea:[[NSTrackingArea alloc] initWithRect:NSZeroRect
                options:NSTrackingMouseEnteredAndExited|NSTrackingMouseMoved|NSTrackingActiveAlways|NSTrackingInVisibleRect
                owner:self userInfo:nil]];
            self.window.acceptsMouseMovedEvents = YES;
            [self makeToolbar];
            [self makeStage];
            [[NSNotificationCenter defaultCenter] addObserver:self selector:@selector(resized:)
                name:NSWindowDidResizeNotification object:window];
            [[NSNotificationCenter defaultCenter] addObserver:self selector:@selector(resized:)
                name:NSWindowDidMoveNotification object:window];
            [[NSNotificationCenter defaultCenter] addObserver:self selector:@selector(resized:)
                name:NSWindowDidEnterFullScreenNotification object:window];
            [[NSNotificationCenter defaultCenter] addObserver:self selector:@selector(resized:)
                name:NSWindowDidExitFullScreenNotification object:window];
            return;
        }
    }
}

- (void)makeToolbar {
    self.toolbar = [[NSVisualEffectView alloc] initWithFrame:NSMakeRect(0, 52, KHToolbarWidth, 60)];
    self.toolbar.material = NSVisualEffectMaterialHUDWindow;
    self.toolbar.blendingMode = NSVisualEffectBlendingModeWithinWindow;
    self.toolbar.state = NSVisualEffectStateActive;
    self.toolbar.appearance = [NSAppearance appearanceNamed:NSAppearanceNameDarkAqua];
    self.toolbar.wantsLayer = YES;
    self.toolbar.layer.cornerRadius = 10;
    self.toolbar.hidden = YES;
    self.buttons = [NSMutableDictionary dictionary];
    NSArray *entries = @[@[@"pause", @"pause.fill", KHLocalized(@"暂停", @"Pause")],
        @[@"vocal_mode", @"music.note", KHLocalized(@"切换原唱", @"Switch vocals")],
        @[@"lyrics", @"captions.bubble.fill", KHLocalized(@"隐藏歌词", @"Hide lyrics")],
        @[@"scoring", @"waveform", KHLocalized(@"打开评分", @"Turn on scoring")], @[@"skip", @"forward.end.fill", KHLocalized(@"切歌", @"Next")],
        @[@"next_lyric", @"forward.fill", KHLocalized(@"跳间奏", @"Skip interlude")]];
    NSUInteger index = 0;
    for (NSArray *entry in entries) {
        KHControlButton *button = [[KHControlButton alloc] initWithFrame:NSMakeRect(8 + index*48, 8, 44, 44)];
        button.bezelStyle = NSBezelStyleRegularSquare;
        button.bordered = NO;
        button.image = [NSImage imageWithSystemSymbolName:entry[1] accessibilityDescription:entry[2]];
        button.imagePosition = NSImageOnly;
        button.identifier = entry[0];
        button.toolTip = entry[2];
        [button setAccessibilityLabel:entry[2]];
        button.target = self;
        button.action = @selector(control:);
        button.enabled = NO;
        [self.toolbar addSubview:button];
        self.buttons[entry[0]] = button;
        index++;
    }
    [self.original addSubview:self.toolbar positioned:NSWindowAbove relativeTo:self.renderer];
    [self layoutToolbar];
}

- (void)makeStage {
    WKWebViewConfiguration *configuration = [[WKWebViewConfiguration alloc] init];
    configuration.mediaTypesRequiringUserActionForPlayback = WKAudiovisualMediaTypeNone;  // the learn metronome
    [configuration.userContentController addScriptMessageHandler:self name:@"stage"];
    self.stage = [[KHStageView alloc] initWithFrame:self.original.bounds configuration:configuration];
    [self.stage setValue:@NO forKey:@"drawsBackground"];
    self.stage.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
    self.stage.navigationDelegate = self;  // retries a load that failed before the HTTP server listened
    [self.original addSubview:self.stage positioned:NSWindowAbove relativeTo:self.renderer];
    [self loadStage];
    [self layoutToolbar];
}

- (void)loadStage {
    [self.stage loadRequest:[NSURLRequest requestWithURL:[NSURL URLWithString:@"/stage.html" relativeToURL:self.url].absoluteURL]];
}

- (void)userContentController:(WKUserContentController *)controller didReceiveScriptMessage:(WKScriptMessage *)message {
    (void)controller;
    NSURL *source = message.frameInfo.request.URL;
    NSDictionary *body = KHDictionary(message.body);
    if (![message.name isEqualToString:@"stage"] || !message.frameInfo.isMainFrame || ![source.host isEqualToString:self.url.host]
            || ![source.port isEqual:self.url.port]) return;
    if ([body[@"ready"] isEqual:@YES]) { [self sendStageInset]; return; }
    NSDictionary *tick = KHDictionary(body[@"tick"]);
    if (tick.count) {
        if (!KHNumber(tick[@"delay"]) || [tick[@"delay"] doubleValue] < 0 || [tick[@"delay"] doubleValue] > 2) return;
        if (!self.metronome) self.metronome = [KHMetronome new];
        NSString *device = [tick[@"device"] isKindOfClass:NSString.class] && [tick[@"device"] length] <= 512 ? tick[@"device"] : nil;
        [self.metronome tickIn:[tick[@"delay"] doubleValue] accent:[tick[@"accent"] isEqual:@YES] device:device];
        return;
    }
    NSDictionary *note = KHDictionary(body[@"note"]);
    if (note.count) {
        double delay = [note[@"delay"] doubleValue], duration = [note[@"duration"] doubleValue], midi = [note[@"midi"] doubleValue];
        double volume = KHNumber(note[@"volume"]) ? [note[@"volume"] doubleValue] : 1;
        if (!KHNumber(note[@"delay"]) || !KHNumber(note[@"duration"]) || !KHNumber(note[@"midi"]) || delay < 0 || delay > 2
                || duration < 0.02 || duration > 8 || midi < 21 || midi > 108 || !(volume > 0 && volume <= 2)) return;
        if (!self.metronome) self.metronome = [KHMetronome new];
        NSString *device = [note[@"device"] isKindOfClass:NSString.class] && [note[@"device"] length] <= 512 ? note[@"device"] : nil;
        [self.metronome noteIn:delay duration:duration midi:midi volume:volume device:device];
        return;
    }
    if ([body[@"silence"] isEqual:@YES]) { [self.metronome silence]; return; }
    if (![body[@"interactive"] isKindOfClass:NSNumber.class]) return;
    BOOL interactive = [body[@"interactive"] boolValue];
    if (self.stage.interactive == interactive) return;
    self.stage.interactive = interactive;
    if (interactive) {
        self.toolbar.hidden = YES;  // learn mode has its own control bar
    } else {
        [self.metronome stop];
        [self.window makeFirstResponder:self.renderer];  // keys go back to mpv
        if (self.hovered) [self mouseMoved:nil];
    }
}

- (void)sendStageInset {
    [self.stage evaluateJavaScript:[NSString stringWithFormat:@"window.Stage && window.Stage.setInset(%.1f)", self.stageInset]
                 completionHandler:nil];
}

- (void)layoutToolbar {
    // The stage covers the whole player area; the page keeps clear of the window's title bar, which overlaps it.
    self.stage.frame = self.original.bounds;
    NSRect visible = self.window ? [self.original convertRect:self.window.contentLayoutRect fromView:nil] : self.original.bounds;
    CGFloat inset = NSIsEmptyRect(visible) ? 0 : MAX(0, NSMaxY(self.original.bounds) - NSMaxY(visible));
    if (inset != self.stageInset) { self.stageInset = inset; [self sendStageInset]; }
    self.toolbar.frame = NSMakeRect(MAX(0, (self.original.bounds.size.width-KHToolbarWidth)/2), 52, KHToolbarWidth, 60);
}

- (void)mouseEntered:(NSEvent *)event { self.hovered = YES; [self mouseMoved:event]; }
- (void)mouseExited:(NSEvent *)event { (void)event; self.hovered = NO; self.toolbar.hidden = YES; }
- (void)mouseMoved:(NSEvent *)event {
    (void)event;
    if (!self.hovered || self.stage.interactive) return;
    [NSCursor.arrowCursor set];
    self.lastToolbarMotion = NSProcessInfo.processInfo.systemUptime;
    if (self.toolbar.hidden) {
        self.toolbar.hidden = NO;
        [self refreshState];
    }
}

- (void)updateToolbarVisibility {
    if (self.toolbar.hidden || NSProcessInfo.processInfo.systemUptime - self.lastToolbarMotion < 2.5) return;
    NSPoint pointer = [self.toolbar convertPoint:self.window.mouseLocationOutsideOfEventStream fromView:nil];
    if (!NSPointInRect(pointer, self.toolbar.bounds) && NSEvent.pressedMouseButtons == 0) self.toolbar.hidden = YES;
}

- (BOOL)canJump:(NSDictionary *)state {
    NSDictionary *player = KHDictionary(state[@"player"]);
    if (!KHNumber(player[@"position_s"]) || [player[@"position_s"] doubleValue] < 0) return NO;
    double position = [player[@"position_s"] doubleValue]*1000;
    double nearest = INFINITY;
    for (id entry in [state[@"lyric_lines"] isKindOfClass:NSArray.class] ? state[@"lyric_lines"] : @[]) {
        NSDictionary *line = KHDictionary(entry);
        if (!KHNumber(line[@"start_ms"]) || !KHNumber(line[@"end_ms"])) continue;
        double start = [line[@"start_ms"] doubleValue], end = [line[@"end_ms"] doubleValue];
        if (start <= position && position < end) return NO;
        if (start > position) nearest = MIN(nearest, start);
    }
    if (isfinite(nearest)) return nearest-position > 3000;
    NSDictionary *cue = KHDictionary(state[@"lyric_ending_cue"]);
    return [KHString(cue[@"kind"]) isEqualToString:@"section_end"] && KHNumber(cue[@"start_ms"])
        && position >= [cue[@"start_ms"] doubleValue];
}

- (void)paintControls {
    KHRefreshLanguage();
    for (NSArray *entry in @[@[@"skip", KHLocalized(@"切歌", @"Next")],
            @[@"next_lyric", KHLocalized(@"跳间奏", @"Skip interlude")]]) {
        self.buttons[entry[0]].toolTip = entry[1];
        [self.buttons[entry[0]] setAccessibilityLabel:entry[1]];
    }
    NSDictionary *current = KHDictionary(self.state[@"current"]);
    BOOL karaoke = current.count > 0;
    BOOL singIdle = !karaoke && KHString(KHDictionary(self.state[@"idle_preview"])[@"asset_key"]).length > 0;
    BOOL sourceAccompaniment = KHNumber(current[@"source_accompaniment"]) && [current[@"source_accompaniment"] boolValue];
    BOOL playable = karaoke || KHPlaybackIdentity(self.state).length > 0;
    NSDictionary *player = KHDictionary(self.state[@"player"]);
    BOOL paused = [KHString(player[@"status"]) isEqualToString:@"paused"];
    BOOL active = paused || [KHString(player[@"status"]) isEqualToString:@"playing"];
    for (NSString *key in self.buttons) self.buttons[key].enabled = !self.busy && playable;
    self.buttons[@"pause"].image = [NSImage imageWithSystemSymbolName:paused ? @"play.fill" : @"pause.fill"
        accessibilityDescription:paused ? KHLocalized(@"继续", @"Resume") : KHLocalized(@"暂停", @"Pause")];
    self.buttons[@"pause"].toolTip = paused ? KHLocalized(@"继续", @"Resume") : KHLocalized(@"暂停", @"Pause");
    [self.buttons[@"pause"] setAccessibilityLabel:self.buttons[@"pause"].toolTip];
    BOOL original = [KHString(player[@"vocal_mode"]) isEqualToString:@"original"];
    NSArray<NSString *> *vocalModes = KHAvailableVocalModes(player);
    NSString *vocalMode = sourceAccompaniment ? @"pure_instrumental" : KHString(player[@"vocal_mode"]);
    NSString *symbol = singIdle ? @"mic.fill" : KHVocalModeSymbol(vocalMode);
    self.buttons[@"vocal_mode"].image = [NSImage imageWithSystemSymbolName:symbol
        accessibilityDescription:singIdle ? KHLocalized(@"点唱这首歌", @"Sing this song") : KHVocalModeLabel(vocalMode)];
    BOOL canSwitchVocal = [vocalModes containsObject:KHNextVocalMode(player)];
    NSString *currentLabel = KHVocalModeLabel(KHString(player[@"vocal_mode"]));
    self.buttons[@"vocal_mode"].toolTip = singIdle ? KHLocalized(@"点唱这首歌", @"Sing this song") : sourceAccompaniment ? KHLocalized(@"原曲作伴奏", @"Source accompaniment") : canSwitchVocal
        ? [NSString stringWithFormat:KHLocalized(@"当前%@，切换%@", @"Current: %@; switch to %@"), currentLabel, KHVocalModeLabel(KHNextVocalMode(player))]
        : [KHLocalized(@"当前", @"Current: ") stringByAppendingString:currentLabel];
    self.buttons[@"vocal_mode"].contentTintColor = !singIdle && !sourceAccompaniment && original ? NSColor.systemPurpleColor : NSColor.labelColor;
    [self.buttons[@"vocal_mode"] setAccessibilityLabel:self.buttons[@"vocal_mode"].toolTip];
    // Same rules as the web controller's lyrics and scoring toggles; the accent tint marks a toggle that is on.
    BOOL learning = karaoke && [KHDictionary(self.state[@"learning"])[@"item_id"] isEqual:current[@"id"]];
    BOOL lyricsAvailable = [player[@"lyrics_visible"] isKindOfClass:NSNumber.class];
    BOOL lyricsVisible = ![player[@"lyrics_visible"] isEqual:@NO];
    [self paintToggle:@"lyrics" symbol:lyricsVisible ? @"captions.bubble.fill" : @"captions.bubble" on:lyricsVisible
        label:!lyricsAvailable ? KHLocalized(@"歌词开关不可用", @"Lyrics toggle unavailable")
            : lyricsVisible ? KHLocalized(@"隐藏歌词", @"Hide lyrics") : KHLocalized(@"显示歌词", @"Show lyrics")];
    self.buttons[@"lyrics"].enabled = !self.busy && playable && lyricsAvailable && !learning;
    NSDictionary *scoring = KHDictionary(self.state[@"scoring"]);
    BOOL songPlaying = karaoke && active;
    BOOL scoringOn = [scoring[@"enabled"] isEqual:@YES];
    BOOL notesMissing = songPlaying && ([self.state[@"notes_available"] isEqual:@NO]
        || [KHString(scoring[@"status"]) isEqualToString:@"unavailable"]);
    [self paintToggle:@"scoring" symbol:scoringOn ? @"waveform" : @"waveform.slash" on:scoringOn
        label:scoringOn ? KHLocalized(@"关闭评分", @"Turn off scoring") : notesMissing
            ? KHLocalized(@"没有带时间的歌词或人声音高，无法评分", @"No timed lyrics or vocal pitch to score")
            : KHLocalized(@"打开评分", @"Turn on scoring")];
    self.buttons[@"scoring"].enabled = !self.busy && songPlaying && !learning && (scoringOn || !notesMissing);
    self.buttons[@"vocal_mode"].enabled = !self.busy && (singIdle || (karaoke && active && !sourceAccompaniment
        && canSwitchVocal));
    self.buttons[@"next_lyric"].enabled = !self.busy && karaoke && active && [self canJump:self.state];
}

- (void)paintToggle:(NSString *)key symbol:(NSString *)symbol on:(BOOL)on label:(NSString *)label {
    NSButton *button = self.buttons[key];
    button.image = [NSImage imageWithSystemSymbolName:symbol accessibilityDescription:label];
    button.contentTintColor = on ? NSColor.controlAccentColor : NSColor.labelColor;
    button.toolTip = label;
    [button setAccessibilityLabel:label];
}

- (void)refreshState {
    if (self.reading || self.busy) return;
    self.reading = YES;
    [self request:@"/api/state" body:nil completion:^(NSDictionary *value) {
        self.reading = NO;
        if (value) self.state = value;
        [self paintControls];
    }];
}

- (void)control:(NSButton *)button {
    if (self.busy || !button.enabled) return;
    NSString *action = button.identifier;
    if ([action isEqualToString:@"scoring"]) {
        // The answer holds only the scoring settings, so the toolbar reads the full state again.
        BOOL enable = ![KHDictionary(self.state[@"scoring"])[@"enabled"] isEqual:@YES];
        self.busy = YES; [self paintControls];
        [self request:@"/api/scoring" body:@{@"enabled": enable ? @YES : @NO} completion:^(NSDictionary *answer) {
            (void)answer; self.busy = NO; [self paintControls]; [self refreshState];
        }];
        return;
    }
    NSDictionary *observed = self.state;
    id generation = observed[@"generation"];
    NSDictionary *observedIdle = KHDictionary(observed[@"idle_preview"]);
    NSDictionary *observedPlayer = KHDictionary(observed[@"player"]);
    BOOL singIdle = [action isEqualToString:@"vocal_mode"] && !KHDictionary(observed[@"current"]).count
        && KHString(observedIdle[@"asset_key"]).length > 0;
    NSString *identity = singIdle ? [@"idle-song:" stringByAppendingString:KHString(observedIdle[@"asset_key"])]
        : KHPlaybackIdentity(observed);
    BOOL selectingVocal = [action isEqualToString:@"vocal_mode"] && !singIdle;
    BOOL lyrics = [action isEqualToString:@"lyrics"];
    BOOL showLyrics = [observedPlayer[@"lyrics_visible"] isEqual:@NO];
    NSString *chosen = singIdle ? @"idle_sing" : selectingVocal ? @"vocal_mode" : lyrics ? @"lyrics_visibility"
        : [action isEqualToString:@"pause"] && [KHString(observedPlayer[@"status"]) isEqualToString:@"paused"] ? @"resume" : action;
    NSString *vocal = KHNextVocalMode(observedPlayer);
    NSString *key = [NSString stringWithFormat:@"%@:%@:%@:%@:%@",identity,generation,action,chosen,selectingVocal ? vocal
        : lyrics ? (showLyrics ? @"show" : @"hide") : @""];
    self.busy = YES;
    [self paintControls];
    [self request:@"/api/state" body:nil completion:^(NSDictionary *fresh) {
        NSDictionary *current = KHDictionary(fresh[@"current"]), *idle = KHDictionary(fresh[@"idle_preview"]);
        NSDictionary *freshPlayer = KHDictionary(fresh[@"player"]);
        if (fresh) self.state = fresh;
        if (!fresh || !KHNumber(fresh[@"generation"]) || (!current.count && !idle.count)
                || ![fresh[@"generation"] isEqual:generation] || !identity.length
                || (singIdle ? ![KHString(idle[@"asset_key"]) isEqualToString:KHString(observedIdle[@"asset_key"])]
                             : ![KHPlaybackIdentity(fresh) isEqualToString:identity])
                || (selectingVocal && KHNumber(current[@"source_accompaniment"])
                    && [current[@"source_accompaniment"] boolValue])
                || (selectingVocal && (![@[@"paused", @"playing"] containsObject:KHString(freshPlayer[@"status"])]
                    || ![KHAvailableVocalModes(freshPlayer) containsObject:vocal]
                    || ![vocal isEqualToString:KHNextVocalMode(freshPlayer)]))
                || ([action isEqualToString:@"next_lyric"] && ![self canJump:fresh])
                || (lyrics && ![freshPlayer[@"lyrics_visible"] isEqual:showLyrics ? @NO : @YES])
                || (singIdle && (current.count || !KHString(idle[@"asset_key"]).length))
                || (!current.count && !singIdle && ![@[@"pause", @"skip", @"lyrics"] containsObject:action])) {
            [self.pendingControls removeObjectForKey:key];
            self.busy = NO; [self paintControls]; return;
        }
        // A failed request may still reach the server, so retrying the same click within 10 s of the failure keeps
        // its request ID. A later click with the same key is a new action, which the server would drop as a repeat.
        NSDictionary *pending = self.pendingControls[key];
        NSDate *retryUntil = pending[@"until"];
        NSMutableDictionary *body = retryUntil && retryUntil.timeIntervalSinceNow > 0 ? [pending[@"body"] mutableCopy] : nil;
        [self.pendingControls removeObjectForKey:key];
        if (!body) {
            body = [@{@"request_id": NSUUID.UUID.UUIDString} mutableCopy];
            if (singIdle) body[@"asset_key"] = idle[@"asset_key"];
            else { body[@"action"] = chosen; body[@"generation"] = fresh[@"generation"]; }
            if (!current.count && !singIdle) body[@"idle_playback_id"] = observedIdle[@"playback_id"];
            if (selectingVocal) body[@"vocal_mode"] = vocal;
            if (lyrics) body[@"lyrics_visible"] = showLyrics ? @YES : @NO;
        }
        [self request:singIdle ? @"/api/idle/enqueue" : @"/api/player/control" body:body completion:^(NSDictionary *answer) {
            self.busy = NO;
            if (answer) {
                if (!singIdle) self.state = answer;
            } else {
                self.pendingControls[key] = @{@"body": body, @"until": [NSDate dateWithTimeIntervalSinceNow:10]};
            }
            [self paintControls];
            if (singIdle) [self refreshState];
        }];
    }];
}

- (void)makePanel {
    if (self.panel) return;
    self.panel = [[KHPanelView alloc] initWithFrame:NSMakeRect(0, 0, 390, 550)];
    self.panel.wantsLayer = YES;
    self.panel.layer.backgroundColor = NSColor.windowBackgroundColor.CGColor;
    WKWebViewConfiguration *configuration = [[WKWebViewConfiguration alloc] init];
    [configuration.userContentController addUserScript:[[WKUserScript alloc]
        initWithSource:@"Object.defineProperty(window, 'karahimeNativeWindow', { value: true });"
        injectionTime:WKUserScriptInjectionTimeAtDocumentStart forMainFrameOnly:YES]];
    if (KHLocalResetAvailable())
        [configuration.userContentController addUserScript:[[WKUserScript alloc]
            initWithSource:@"Object.defineProperty(window, 'karahimeLocalReset', { value: true });"
            injectionTime:WKUserScriptInjectionTimeAtDocumentStart forMainFrameOnly:YES]];
    self.web = [[WKWebView alloc] initWithFrame:self.panel.bounds configuration:configuration];
    self.web.navigationDelegate = self;
    [self.panel addSubview:self.web];
    [self.web loadRequest:[NSURLRequest requestWithURL:self.url]];
}

- (void)layoutPanel {
    [self layoutPresentation];
    self.web.frame = self.panel.bounds;
    [self layoutToolbar];
}

- (void)layoutPresentation {
    if (!self.attached) return;
    [self watchTitlebar];
    NSRect bounds = self.combinedContent.bounds;
    CGFloat titlebarHeight = self.playerTitlebar.bounds.size.height;
    CGFloat inset = [self fullscreen] ? 0 : titlebarHeight;
    NSRect content = NSMakeRect(0, 0, bounds.size.width, MAX(0, bounds.size.height - inset));
    if (!NSEqualRects(self.split.frame, content)) self.split.frame = content;
    self.playerTitlebar.frame = NSMakeRect(0, MAX(0, bounds.size.height - titlebarHeight), bounds.size.width, titlebarHeight);
    [self showSharedTitlebar];
}

- (void)showSharedTitlebar {
    // mpv's mouse-exit fade must not hide the shared application chrome.
    if (!self.attached || [self fullscreen] || self.updatingTitlebar) return;
    self.updatingTitlebar = YES;
    for (NSView *view in self.titlebarViews) {
        if (view.hidden) view.hidden = NO;
        if (view.alphaValue != 1) view.alphaValue = 1;
    }
    self.updatingTitlebar = NO;
}

- (void)watchTitlebar {
    if (!self.playerTitlebar) return;
    NSMutableArray<NSView *> *views = [NSMutableArray arrayWithObject:self.playerTitlebar];
    for (NSNumber *kind in @[@(NSWindowCloseButton), @(NSWindowMiniaturizeButton), @(NSWindowZoomButton)]) {
        NSButton *button = [self.window standardWindowButton:kind.unsignedIntegerValue];
        if (button) [views addObject:button];
        if (button.superview && ![views containsObject:button.superview]) [views addObject:button.superview];
    }
    // AppKit can replace the standard controls when leaving fullscreen.
    if ([views isEqualToArray:self.titlebarViews]) return;
    for (NSView *view in self.titlebarViews) {
        [view removeObserver:self forKeyPath:@"hidden" context:&KHPresenter];
        [view removeObserver:self forKeyPath:@"alphaValue" context:&KHPresenter];
    }
    self.titlebarViews = views;
    for (NSView *view in views) {
        [view addObserver:self forKeyPath:@"hidden" options:0 context:&KHPresenter];
        [view addObserver:self forKeyPath:@"alphaValue" options:0 context:&KHPresenter];
    }
}

- (void)observeValueForKeyPath:(NSString *)keyPath ofObject:(id)object change:(NSDictionary *)change context:(void *)context {
    if (context == &KHPresenter) { [self showSharedTitlebar]; return; }
    [super observeValueForKeyPath:keyPath ofObject:object change:change context:context];
}

- (void)dealloc {
    for (NSView *view in self.titlebarViews) {
        [view removeObserver:self forKeyPath:@"hidden" context:&KHPresenter];
        [view removeObserver:self forKeyPath:@"alphaValue" context:&KHPresenter];
    }
}

- (void)showCombinedWindow {
    if (!self.attached) return;
    [self showPlayerWindow];
}

- (void)showPlayerWindow {
    if (self.window.miniaturized) [self.window deminiaturize:nil];
    [NSApp unhide:nil];
    [self.window makeKeyAndOrderFront:nil];
    [NSApp activateIgnoringOtherApps:YES];
}

- (void)installLifecycle {
    if (self.lifecycleInstalled) return;
    [self installInput];
    // Keep mpv's delegate and its resize/fullscreen callbacks intact.
    Method close = class_getInstanceMethod(self.window.delegate.class, @selector(windowShouldClose:));
    if (close && !KHOriginalWindowShouldClose) {
        KHOriginalWindowShouldClose = (BOOL (*)(id, SEL, NSWindow *))method_getImplementation(close);
        method_setImplementation(close, (IMP)KHWindowShouldClose);
    }
    // mpv handles Dock Quit with an Apple event, bypassing NSApp.terminate.
    [[NSAppleEventManager sharedAppleEventManager] setEventHandler:self
        andSelector:@selector(quitEvent:replyEvent:) forEventClass:kCoreEventClass andEventID:kAEQuitApplication];
    KHRefreshLanguage();
    [self watchQuitMenu:NSApp.mainMenu];
    self.lifecycleInstalled = YES;
}

- (void)watchQuitMenu:(NSMenu *)menu {
    for (NSMenuItem *item in menu.itemArray) {
        if (item.submenu) [self watchQuitMenu:item.submenu];
        BOOL shortcut = [item.keyEquivalent.lowercaseString isEqualToString:@"q"]
            && (item.keyEquivalentModifierMask & NSEventModifierFlagCommand);
        BOOL playerQuit = [NSStringFromSelector(item.action) isEqualToString:@"command:"]
            && [item.title hasPrefix:@"Quit "];
        if (shortcut || playerQuit) {
            item.target = self;
            item.action = @selector(quitApplication:);
            if (shortcut) item.title = KHLocalized(@"退出 KaraHime", @"Quit KaraHime");
        } else if (item.keyEquivalent.length && ![@[@"undo:", @"redo:", @"cut:", @"copy:", @"paste:",
                @"selectAll:", @"hide:", @"hideOtherApplications:", @"performClose:", @"performMiniaturize:"]
                containsObject:NSStringFromSelector(item.action) ?: @""]) {
            item.keyEquivalent = @"";
        }
    }
}

- (void)installInput {
    if (!KHOriginalSendEvent) {
        Method method = class_getInstanceMethod(NSApp.class, @selector(sendEvent:));
        KHAppKitSendEvent = (void (*)(id, SEL, NSEvent *))class_getMethodImplementation(NSApplication.class, @selector(sendEvent:));
        KHOriginalSendEvent = (void (*)(id, SEL, NSEvent *))method_getImplementation(method);
        class_replaceMethod(NSApp.class, @selector(sendEvent:), (IMP)KHSendEvent, method_getTypeEncoding(method));
    }
    [self installMediaControls];
}

- (void)installMediaControls {
    MPRemoteCommandCenter *center = MPRemoteCommandCenter.sharedCommandCenter;
    NSDictionary<NSString *, MPRemoteCommand *> *commands = @{
        @"play":center.playCommand, @"pause":center.pauseCommand,
        @"toggle":center.togglePlayPauseCommand, @"next":center.nextTrackCommand
    };
    for (NSString *action in commands) {
        MPRemoteCommand *command = commands[action];
        [command removeTarget:nil];
        command.enabled = YES;
        [command addTargetWithHandler:^MPRemoteCommandHandlerStatus(MPRemoteCommandEvent *event) {
            (void)event;
            dispatch_async(dispatch_get_main_queue(), ^{ [self mediaControl:action]; });
            return MPRemoteCommandHandlerStatusSuccess;
        }];
    }
    for (MPRemoteCommand *command in @[center.stopCommand, center.previousTrackCommand,
            center.seekForwardCommand, center.seekBackwardCommand, center.changePlaybackPositionCommand]) {
        [command removeTarget:nil];
        command.enabled = NO;
    }
}

- (void)mediaControl:(NSString *)action {
    if (self.busy) return;
    // Media keys also work when the toolbar has never been hovered. Refresh
    // its generation and identity before reusing the guarded button controls.
    [self request:@"/api/state" body:nil completion:^(NSDictionary *fresh) {
        if (!fresh || self.busy) return;
        self.state = fresh;
        [self paintControls];
        NSString *status = KHString(KHDictionary(fresh[@"player"])[@"status"]);
        BOOL paused = [status isEqualToString:@"paused"], playing = [status isEqualToString:@"playing"];
        if (([action isEqualToString:@"play"] && !paused)
                || ([action isEqualToString:@"pause"] && !playing)) return;
        NSString *button = [action isEqualToString:@"next"] ? @"skip" : @"pause";
        if ([@[@"play", @"pause", @"toggle", @"next"] containsObject:action])
            [self control:self.buttons[button]];
    }];
}

- (void)quitApplication:(id)sender { (void)sender; [self requestQuit]; }
- (void)quitEvent:(NSAppleEventDescriptor *)event replyEvent:(NSAppleEventDescriptor *)reply {
    (void)event; (void)reply; [self requestQuit];
}

- (void)postQuitRequest {
    [[NSDistributedNotificationCenter defaultCenter]
        postNotificationName:@"local.karahime.application.quit" object:self.url.port.stringValue ?: @"80"
        userInfo:@{@"pid":@(getpid())} deliverImmediately:YES];
}

- (NSURL *)ownerApplicationURL {
    NSString *bundle = NSProcessInfo.processInfo.environment[@"KARAHIME_APP_BUNDLE"];
    if (bundle.length) return [NSURL fileURLWithPath:bundle isDirectory:YES];
    NSString *root = self.commandPath.stringByDeletingLastPathComponent.stringByDeletingLastPathComponent.stringByDeletingLastPathComponent;
    return [NSURL fileURLWithPath:[root stringByAppendingPathComponent:@"KaraHime.app"] isDirectory:YES];
}

- (BOOL)ownerIsRunning {
    NSURL *expected = self.ownerApplicationURL.URLByResolvingSymlinksInPath;
    for (NSRunningApplication *application in [NSRunningApplication runningApplicationsWithBundleIdentifier:@"local.karahime.launcher"])
        if (!application.terminated && [application.bundleURL.URLByResolvingSymlinksInPath isEqual:expected]) return YES;
    return NO;
}

- (void)reopenOwner {
    NSURL *owner = self.ownerApplicationURL;
    if (self.openingOwner || ![[NSFileManager defaultManager] fileExistsAtPath:owner.path]) return;
    self.openingOwner = YES;
    NSWorkspaceOpenConfiguration *configuration = [NSWorkspaceOpenConfiguration configuration];
    [[NSWorkspace sharedWorkspace] openApplicationAtURL:owner configuration:configuration
        completionHandler:^(NSRunningApplication *application, NSError *error) {
            (void)error;
            dispatch_async(dispatch_get_main_queue(), ^{
                self.openingOwner = NO;
                if (application && self.quitRequested) [self postQuitRequest];
            });
        }];
}

- (void)requestQuit {
    self.quitRequested = YES;
    [self postQuitRequest];
    // A killed launcher leaves the service independent. Reopen its existing
    // app to adopt that service, then repeat Quit when it asks for our status.
    if (![self ownerIsRunning]) [self reopenOwner];
}

- (void)reportPresentation {
    if (!self.window) return;
    self.reportedMode = self.attached ? @"split" : @"separate";
    [[NSDistributedNotificationCenter defaultCenter]
        postNotificationName:@"local.karahime.presentation.state" object:self.url.port.stringValue ?: @"80"
        userInfo:@{@"mode":self.reportedMode, @"pid":@(getpid())} deliverImmediately:YES];
}

- (void)presentationCommand:(NSNotification *)notification {
    if (!NSThread.isMainThread) {
        dispatch_async(dispatch_get_main_queue(), ^{ [self presentationCommand:notification]; });
        return;
    }
    NSString *action = KHString(KHDictionary(notification.userInfo)[@"action"]);
    if ([action isEqualToString:@"quit_ack"]) { self.quitRequested = NO; return; }
    if (![@[@"status", @"show", @"settings"] containsObject:action]) return;
    if ([action isEqualToString:@"show"] || (self.attached && [action isEqualToString:@"settings"])) {
        [self showPlayerWindow];
        if (self.attached && [action isEqualToString:@"settings"])
            [self.web evaluateJavaScript:@"document.getElementById('settings-open')?.click()" completionHandler:nil];
    }
    [self reportPresentation];
    if (self.quitRequested) [self postQuitRequest];
}

- (void)applyMode:(NSString *)mode {
    if (!self.window || ![@[@"separate", @"split"] containsObject:mode]) return;
    BOOL wasAttached = self.attached;
    self.mode = mode;
    if ([mode isEqualToString:@"split"] && !self.attached) {
        [self makePanel];
        self.arranging = YES;
        if (!self.split) {
            self.combinedContent = [[NSView alloc] initWithFrame:self.original.bounds];
            self.split = [[NSSplitView alloc] initWithFrame:self.original.bounds];
            self.split.vertical = YES;
            self.split.dividerStyle = NSSplitViewDividerStyleThin;
            self.split.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
            self.split.delegate = self;
            [self.combinedContent addSubview:self.split];
        }
        [self.panel removeFromSuperview];
        [self.original removeFromSuperview];
        self.window.contentView = self.combinedContent;
        self.attached = YES;
        self.everAttached = YES;
        [self.split addSubview:self.original]; [self.split addSubview:self.panel];
        [self.playerTitlebar removeFromSuperview];
        if (self.playerTitlebar) [self.combinedContent addSubview:self.playerTitlebar positioned:NSWindowAbove relativeTo:nil];
        self.window.minSize = NSMakeSize(MAX(720, self.originalMinimum.width), MAX(500, self.originalMinimum.height));
        [self restoreSplitWindowFrame];
        if (![self fullscreen]) {
            NSSize size = self.window.contentView.bounds.size;
            if (size.width < 720 || size.height < 550)
                [self.window setContentSize:NSMakeSize(MAX(720,size.width),MAX(550,size.height))];
        }
        [self layoutPresentation];
        [self.split adjustSubviews];
        [self.split setPosition:MAX(320,self.split.bounds.size.width-390) ofDividerAtIndex:0];
        self.arranging = NO;
        [self layoutPanel]; [self notifyVideoResize]; [self writeStatus];
        [self saveSplitWindowFrame];
    } else if ([mode isEqualToString:@"separate"] && self.attached) {
        [self saveSplitWindowFrame];
        self.arranging = YES;
        [self.panel removeFromSuperview]; [self.original removeFromSuperview];
        self.attached = NO;
        self.window.contentView = self.original;
        self.window.minSize = self.originalMinimum;
        self.original.frame = self.combinedContent.bounds;
        [self.playerTitlebar removeFromSuperview];
        if (self.playerTitlebar) {
            [self.original addSubview:self.playerTitlebar positioned:NSWindowAbove relativeTo:nil];
            CGFloat height = self.playerTitlebar.bounds.size.height;
            self.playerTitlebar.frame = NSMakeRect(0, MAX(0, self.original.bounds.size.height - height), self.original.bounds.size.width, height);
        }
        self.arranging = NO;
        [self layoutPanel]; [self notifyVideoResize]; [self writeStatus];
    } else [self writeStatus];
    NSApplicationActivationPolicy policy = self.attached ? NSApplicationActivationPolicyAccessory : NSApplicationActivationPolicyRegular;
    if (NSApp.activationPolicy != policy) [NSApp setActivationPolicy:policy];
    if (self.attached && !wasAttached) [self showCombinedWindow];
    if (!self.reportedMode || wasAttached != self.attached) [self reportPresentation];
}

- (void)restoreSplitWindowFrame {
    if (self.splitFrameRestored || !self.attached || [self fullscreen]
            || !(self.window.styleMask & NSWindowStyleMaskTitled)) return;
    self.splitFrameRestored = YES;
    BOOL arranging = self.arranging;
    self.arranging = YES;
    if (![self.window setFrameUsingName:@"KaraHimeSplitPlayer"]) {
        NSScreen *screen = self.window.screen ?: NSScreen.mainScreen;
        if (screen) [self.window setFrame:screen.visibleFrame display:NO];
    }
    self.arranging = arranging;
}

- (void)saveSplitWindowFrame {
    // Save only the combined window's normal frame; separate/fullscreen
    // geometry belongs to mpv and must not replace this preference.
    if (!self.attached || !self.splitFrameRestored || self.arranging || [self fullscreen]
            || !(self.window.styleMask & NSWindowStyleMaskTitled)) return;
    [self.window saveFrameUsingName:@"KaraHimeSplitPlayer"];
}

- (void)resized:(NSNotification *)notification {
    (void)notification;
    if (self.arranging) return;
    [self restoreSplitWindowFrame];
    [self layoutPanel]; [self writeStatus];
    [self saveSplitWindowFrame];
}
- (void)windowDidResize:(NSNotification *)notification { [self resized:notification]; }
- (void)splitViewDidResizeSubviews:(NSNotification *)notification {
    (void)notification;
    if (self.arranging) return;
    [self layoutPanel]; [self notifyVideoResize]; [self writeStatus];
}
- (void)splitView:(NSSplitView *)split resizeSubviewsWithOldSize:(NSSize)oldSize {
    (void)oldSize;
    CGFloat width=split.bounds.size.width, height=split.bounds.size.height;
    CGFloat sidebar=MIN(MAX(360,self.panel.frame.size.width),width-320-split.dividerThickness);
    CGFloat video=MAX(320,width-sidebar-split.dividerThickness);
    self.original.frame=NSMakeRect(0,0,video,height);
    self.panel.frame=NSMakeRect(video+split.dividerThickness,0,MAX(0,width-video-split.dividerThickness),height);
}
- (CGFloat)splitView:(NSSplitView *)split constrainSplitPosition:(CGFloat)position ofSubviewAt:(NSInteger)index {
    (void)index; return MAX(320, MIN(position, split.bounds.size.width-360));
}
- (BOOL)splitView:(NSSplitView *)split canCollapseSubview:(NSView *)view { (void)split; (void)view; return NO; }

- (void)writeStatus {
    if (!self.window || !self.statusPath.length) return;
    NSSize content = self.window.contentView.bounds.size, video = self.renderer.bounds.size;
    NSDictionary *status = @{@"mode":self.mode ?: @"separate", @"content_width":@(content.width), @"content_height":@(content.height),
        @"video_width":@(video.width), @"video_height":@(video.height), @"backing_scale":@(self.window.backingScaleFactor),
        @"fullscreen":@([self fullscreen]), @"zoomed":@(self.window.zoomed), @"attached":@(self.attached)};
    if (![status isEqualToDictionary:self.lastStatus]) { KHWritePrivate(self.statusPath,status); self.lastStatus=status; }
}

- (void)tick {
    if (!self.window) [self discoverWindow];
    if (!self.window) return;
    if (self.quitRequested) [self postQuitRequest];
    KHRefreshLanguage();
    [self watchQuitMenu:NSApp.mainMenu];
    NSString *mode = KHString(KHReadPrivate(self.commandPath)[@"mode"]);
    if ([@[@"split",@"separate"] containsObject:mode]) [self applyMode:mode];
    // Restored split mode can create the web view before the HTTP server listens.
    // Retry failed loads only; successful pages retain their unfinished inputs.
    if (self.attached && self.controllerRetryAt && self.controllerRetryAt.timeIntervalSinceNow <= 0 && !self.web.loading) {
        self.controllerRetryAt = nil;
        [self.web loadRequest:[NSURLRequest requestWithURL:self.url]];
    }
    // The stage overlay loads on the same tick as a restored panel, so it can fail the same way; a crash also blanks it.
    if (self.stageRetryAt && self.stageRetryAt.timeIntervalSinceNow <= 0 && !self.stage.loading) {
        self.stageRetryAt = nil;
        [self loadStage];
    }
    [self updateToolbarVisibility];
    if (!self.toolbar.hidden && (++self.tickCount % 2 == 0)) [self refreshState];
}

- (void)webView:(WKWebView *)webView didFinishNavigation:(WKNavigation *)navigation {
    (void)navigation;
    if (webView == self.stage) self.stageRetryAt = nil;
    else self.controllerRetryAt = nil;
}

- (void)webView:(WKWebView *)webView didFailNavigation:(WKNavigation *)navigation withError:(NSError *)error {
    (void)navigation;
    if ([error.domain isEqualToString:NSURLErrorDomain] && error.code == NSURLErrorCancelled) return;
    if (webView == self.stage) self.stageRetryAt = [NSDate dateWithTimeIntervalSinceNow:2];
    else self.controllerRetryAt = [NSDate dateWithTimeIntervalSinceNow:2];
}

- (void)webView:(WKWebView *)webView didFailProvisionalNavigation:(WKNavigation *)navigation withError:(NSError *)error {
    [self webView:webView didFailNavigation:navigation withError:error];
}

- (void)webViewWebContentProcessDidTerminate:(WKWebView *)webView {
    if (webView == self.stage) self.stageRetryAt = [NSDate dateWithTimeIntervalSinceNow:2];
    else self.controllerRetryAt = [NSDate dateWithTimeIntervalSinceNow:2];
}

- (void)webView:(WKWebView *)webView decidePolicyForNavigationAction:(WKNavigationAction *)action decisionHandler:(void (^)(WKNavigationActionPolicy))decisionHandler {
    (void)webView;
    NSURL *url = action.request.URL;
    if ([url.scheme.lowercaseString isEqualToString:@"karahime"]) {
        decisionHandler(WKNavigationActionPolicyCancel);
        NSURL *source = action.sourceFrame.request.URL;
        BOOL localSource = [source.scheme isEqual:self.url.scheme] && [source.host isEqual:self.url.host]
            && [source.port ?: @80 isEqual:self.url.port ?: @80];
        if (action.navigationType == WKNavigationTypeLinkActivated && localSource
                && [url.absoluteString isEqualToString:@"karahime://check-for-updates"]) {
            [[NSDistributedNotificationCenter defaultCenter] postNotificationName:@"local.karahime.application.check-for-updates"
                object:self.url.port.stringValue ?: @"80" userInfo:nil deliverImmediately:YES];
        } else if (action.navigationType == WKNavigationTypeLinkActivated && localSource
                && [url.host isEqualToString:@"reset-local-data"]) {
            [[NSDistributedNotificationCenter defaultCenter] postNotificationName:@"local.karahime.application.reset-local-data"
                object:self.url.port.stringValue ?: @"80" userInfo:@{@"url": url.absoluteString} deliverImmediately:YES];
        }
        return;
    }
    if (action.navigationType == WKNavigationTypeLinkActivated && [url.scheme.lowercaseString isEqualToString:@"mailto"]) {
        decisionHandler(WKNavigationActionPolicyCancel);
        if (![[NSWorkspace sharedWorkspace] URLForApplicationToOpenURL:url] || ![[NSWorkspace sharedWorkspace] openURL:url]) {
            NSPasteboard *pasteboard = NSPasteboard.generalPasteboard;
            [pasteboard clearContents];
            [pasteboard setString:@"support@karahime.space" forType:NSPasteboardTypeString];
            NSAlert *alert = [NSAlert new];
            alert.messageText = KHLocalized(@"无法打开邮件应用", @"Unable to Open Mail");
            alert.informativeText = KHLocalized(@"支持邮箱已复制：support@karahime.space", @"Support email copied: support@karahime.space");
            [alert addButtonWithTitle:KHLocalized(@"好", @"OK")];
            if (webView.window.isVisible) [alert beginSheetModalForWindow:webView.window completionHandler:nil];
            else [alert runModal];
        }
        return;
    }
    BOOL same = [url.scheme isEqual:self.url.scheme] && [url.host isEqual:self.url.host]
        && [url.port ?: @80 isEqual:self.url.port ?: @80];
    if (action.navigationType == WKNavigationTypeLinkActivated && !same && (!action.targetFrame || action.targetFrame.mainFrame)
            && ([url.scheme isEqualToString:@"http"] || [url.scheme isEqualToString:@"https"])) {
        decisionHandler(WKNavigationActionPolicyCancel);
        [[NSWorkspace sharedWorkspace] openURL:url];
        return;
    }
    decisionHandler(!action.targetFrame.mainFrame || same || [url.scheme isEqualToString:@"blob"]
        ? WKNavigationActionPolicyAllow : WKNavigationActionPolicyCancel);
}
@end

__attribute__((constructor)) static void KHInstallController(void) {
    KHWatchDefaultOutput(NSProcessInfo.processInfo.arguments);
    const char *urlString=getenv("KH_CONTROLLER_URL"), *command=getenv("KH_PRESENTATION_FILE"), *status=getenv("KH_PRESENTATION_STATUS_FILE");
    if (!urlString || !command || command[0]!='/') return;
    NSURL *url = [NSURL URLWithString:[NSString stringWithUTF8String:urlString]];
    if (!url.host.length || ![url.scheme isEqualToString:@"http"] || url.user.length || url.password.length) return;
    dispatch_async(dispatch_get_main_queue(), ^{
        [NSApp setActivationPolicy:NSApplicationActivationPolicyAccessory];
        KHPresenter=[KHPresentation new];
        KHPresenter.url=url;
        KHPresenter.commandPath=[NSString stringWithUTF8String:command];
        if (status && status[0]=='/') KHPresenter.statusPath=[NSString stringWithUTF8String:status];
        [[NSDistributedNotificationCenter defaultCenter] addObserver:KHPresenter selector:@selector(presentationCommand:)
            name:@"local.karahime.presentation.command" object:url.port.stringValue ?: @"80"
            suspensionBehavior:NSNotificationSuspensionBehaviorDeliverImmediately];
        KHPresenter.mode=@"separate";
        KHPresenter.pendingControls=[NSMutableDictionary dictionary];
        KHPresenter.session=[NSURLSession sessionWithConfiguration:NSURLSessionConfiguration.ephemeralSessionConfiguration];
        KHPresenter.timer=[NSTimer scheduledTimerWithTimeInterval:.5 repeats:YES block:^(NSTimer *timer){(void)timer; [KHPresenter tick];}];
        [[NSRunLoop mainRunLoop] addTimer:KHPresenter.timer forMode:NSRunLoopCommonModes];
    });
}
