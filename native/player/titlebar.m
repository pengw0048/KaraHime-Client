// Restrict title-bar double-click handling to the owning player process.
#import <Cocoa/Cocoa.h>
#import <dispatch/dispatch.h>
#include <fcntl.h>
#include <math.h>
#include <sys/stat.h>
#include <unistd.h>

static id KHMonitor;
static __weak NSWindow *KHFirstWindow;
static NSPoint KHFirstPoint;
static NSTimeInterval KHFirstUp;
static __weak NSWindow *KHDownWindow;
static NSPoint KHDownScreenPoint;
static __weak NSWindow *KHPendingWindow;
static NSPoint KHPendingPoint;
static int KHProbe = -1;

static void KHOpenProbe(void) {
    const char *path = getenv("KH_WINDOW_PROBE_FILE");
    if (!path || path[0] != '/') return;
    int descriptor = open(path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC | O_NOFOLLOW, 0600);
    if (descriptor < 0) return;
    struct stat info;
    if (fstat(descriptor, &info) || !S_ISREG(info.st_mode) || info.st_uid != geteuid()) {
        close(descriptor);
        return;
    }
    fchmod(descriptor, 0600);
    KHProbe = descriptor;
}

static void KHRecord(NSString *method, NSEvent *event, NSWindow *window) {
    if (KHProbe < 0) return;
    NSPoint point = event ? event.locationInWindow : NSZeroPoint;
    NSDictionary *record = @{
        @"method": method, @"event_type": @(event ? event.type : 0),
        @"click_count": @(event ? event.clickCount : 0),
        @"timestamp": @(event ? event.timestamp : 0),
        @"window_number": @(window ? window.windowNumber : 0),
        @"x": @(point.x), @"y": @(point.y),
        @"window_height": @(window ? window.frame.size.height : 0),
        @"zoomed": @(window ? window.isZoomed : NO)
    };
    NSData *data = [NSJSONSerialization dataWithJSONObject:record options:0 error:nil];
    if (!data) return;
    write(KHProbe, data.bytes, data.length);
    write(KHProbe, "\n", 1);
}

static BOOL KHNear(NSPoint first, NSPoint second) {
    return hypot(first.x - second.x, first.y - second.y) <= 4.0;
}

static BOOL KHIsTitleArea(NSEvent *event, NSWindow *window) {
    if (!window || [window isKindOfClass:[NSPanel class]]) return NO;
    NSWindowStyleMask style = window.styleMask;
    if (!(style & NSWindowStyleMaskTitled) || !(style & NSWindowStyleMaskResizable)
            || (style & NSWindowStyleMaskFullScreen)) return NO;
    // AppKit event locations and window frames are in logical points, even
    // when the display's backing scale is 2. Full-size content is included.
    NSPoint point = event.locationInWindow;
    NSSize size = window.frame.size;
    if ([window respondsToSelector:@selector(contentView)]) {
        NSView *hit = [window.contentView hitTest:[window.contentView convertPoint:point fromView:nil]];
        for (NSView *view = hit; view; view = view.superview)
            if ([view isKindOfClass:NSControl.class]) return NO;
    }
    for (NSNumber *kind in @[@(NSWindowCloseButton), @(NSWindowMiniaturizeButton), @(NSWindowZoomButton)]) {
        NSButton *button = [window standardWindowButton:kind.unsignedIntegerValue];
        if (button && !button.isHidden && NSPointInRect(point, [button convertRect:button.bounds toView:nil]))
            return NO;
    }
    return point.x >= 0 && point.x < size.width
        && point.y >= size.height - 32.0 && point.y <= size.height;
}

static NSEvent *KHHandle(NSEvent *event) {
    NSWindow *window = event.window;
    if (!window && event.windowNumber > 0)
        window = [NSApp windowWithWindowNumber:event.windowNumber];
    BOOL titleArea = KHIsTitleArea(event, window);
    KHRecord(titleArea ? @"top_event" : @"outside_event", event, window);
    if (event.type == NSEventTypeLeftMouseUp && KHPendingWindow == window && window) {
        BOOL activate = titleArea && KHNear(KHPendingPoint, event.locationInWindow);
        KHPendingWindow = nil;
        KHFirstWindow = nil;
        KHFirstUp = 0;
        if (activate) {
            // The known working Cocoa zoom path preserves the user's normal
            // frame and toggles the standard frame within the visible screen.
            [window zoom:nil];
            KHRecord(@"zoom", event, window);
        } else {
            KHRecord(@"cancel_second_click", event, window);
        }
        // The second down was withheld too. Do not let native title-bar or
        // mpv/Lua handlers perform a second action for this same double-click.
        return nil;
    }
    if (!titleArea) {
        KHDownWindow = nil;
        KHPendingWindow = nil;
        KHFirstWindow = nil;
        KHFirstUp = 0;
        return event;
    }
    if (event.type == NSEventTypeLeftMouseDown) {
        NSTimeInterval elapsed = event.timestamp - KHFirstUp;
        BOOL samePair = KHFirstWindow == window && KHFirstUp > 0
            && elapsed >= 0 && elapsed <= [NSEvent doubleClickInterval]
            && KHNear(KHFirstPoint, event.locationInWindow);
        if (event.clickCount > 1 || samePair) {
            KHPendingWindow = window;
            KHPendingPoint = event.locationInWindow;
            KHRecord(event.clickCount > 1 ? @"second_down_count" : @"second_down_interval", event, window);
            return nil;
        }
        KHPendingWindow = nil;
        KHDownWindow = window;
        KHDownScreenPoint = [window convertPointToScreen:event.locationInWindow];
    } else if (event.type == NSEventTypeLeftMouseUp) {
        // Some synthesized clicks expose the count only on mouse-up.
        if (event.clickCount > 1) {
            KHFirstWindow = nil;
            KHFirstUp = 0;
            [window zoom:nil];
            KHRecord(@"zoom_up_count", event, window);
            return nil;
        }
        // Moving the title bar moves its window too, so compare screen points
        // rather than treating the unchanged window-local point as a click.
        if (KHDownWindow != window || !KHNear(KHDownScreenPoint, [window convertPointToScreen:event.locationInWindow])) {
            KHDownWindow = nil;
            KHFirstWindow = nil;
            KHFirstUp = 0;
            return event;
        }
        KHDownWindow = nil;
        KHFirstWindow = window;
        KHFirstPoint = event.locationInWindow;
        KHFirstUp = event.timestamp;
        KHRecord(@"first_up", event, window);
    }
    return event;
}

__attribute__((constructor)) static void KHInstallTitlebarBridge(void) {
    dispatch_async(dispatch_get_main_queue(), ^{
        @autoreleasepool {
            KHOpenProbe();
            KHMonitor = [NSEvent addLocalMonitorForEventsMatchingMask:
                NSEventMaskLeftMouseDown | NSEventMaskLeftMouseUp
                handler:^NSEvent *(NSEvent *event) { return KHHandle(event); }];
            KHRecord(@"installed", nil, nil);
        }
    });
}
