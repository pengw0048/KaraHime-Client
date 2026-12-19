// mpv 0.41 updates CoreAudio latency on hotplug but leaves the old output open.
#import <Foundation/Foundation.h>
#import <CoreAudio/CoreAudio.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

static const AudioObjectPropertyAddress KHDefaultOutput = {
    kAudioHardwarePropertyDefaultOutputDevice, kAudioObjectPropertyScopeGlobal,
    kAudioObjectPropertyElementMain
};

static AudioDeviceID KHReadDefaultOutput(void) {
    AudioDeviceID device = kAudioObjectUnknown;
    UInt32 size = sizeof(device);
    return AudioObjectGetPropertyData(kAudioObjectSystemObject, &KHDefaultOutput, 0, NULL,
                                      &size, &device) == noErr ? device : kAudioObjectUnknown;
}

static BOOL KHReloadOutput(NSString *path) {
    struct sockaddr_un address = {.sun_family = AF_UNIX};
    if (![path getFileSystemRepresentation:address.sun_path maxLength:sizeof(address.sun_path)]) return NO;
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) return NO;
    int enabled = 1;
    struct timeval timeout = {.tv_sec = 1};
    static const char command[] = "{\"command\":[\"ao-reload\"]}\n";
    BOOL sent = setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &enabled, sizeof(enabled)) == 0 &&
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof(timeout)) == 0 &&
        connect(fd, (struct sockaddr *)&address, sizeof(address)) == 0 &&
        send(fd, command, sizeof(command) - 1, 0) == sizeof(command) - 1;
    close(fd);
    return sent;
}

static void KHWatchDefaultOutput(NSArray<NSString *> *arguments) {
    NSString *path = nil;
    for (NSString *arg in arguments) {
        if ([arg hasPrefix:@"--audio-device="] && ![arg isEqualToString:@"--audio-device=auto"]) return;
        if ([arg hasPrefix:@"--input-ipc-server="]) path = [arg substringFromIndex:@"--input-ipc-server=".length];
    }
    if (!path.isAbsolutePath) return;

    // The bridge lives for the lifetime of this mpv process. Keep IPC off
    // both the main thread and CoreAudio's notification thread.
    dispatch_queue_t queue = dispatch_queue_create("local.karahime.output", DISPATCH_QUEUE_SERIAL);
    dispatch_async(queue, ^{
        __block AudioDeviceID previous = kAudioObjectUnknown;
        __block NSUInteger generation = 0;
        OSStatus status = AudioObjectAddPropertyListenerBlock(kAudioObjectSystemObject, &KHDefaultOutput, queue,
            ^(UInt32 count, const AudioObjectPropertyAddress *addresses) {
                (void)count; (void)addresses;
                // HDMI negotiation can publish several routes in quick succession.
                NSUInteger change = ++generation;
                dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 150 * NSEC_PER_MSEC), queue, ^{
                    if (change != generation) return;
                    AudioDeviceID current = KHReadDefaultOutput();
                    if (current == kAudioObjectUnknown || current == previous) return;
                    if (KHReloadOutput(path)) {
                        previous = current;
                        fprintf(stderr, "Default audio output changed, requested mpv output reload\n");
                    } else {
                        fprintf(stderr, "Could not request mpv output reload\n");
                    }
                });
            });
        if (status == noErr) previous = KHReadDefaultOutput();
        else fprintf(stderr, "Could not observe default audio output (%d)\n", (int)status);
    });
}
