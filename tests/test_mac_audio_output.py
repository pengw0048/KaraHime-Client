"""Simulate CoreAudio notifications without switching the host's output."""

import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

import pytest


@pytest.mark.skipif(sys.platform != "darwin", reason="Requires CoreAudio")
def test_default_output_change_requests_one_reload_per_settled_route(tmp_path):
    source = tmp_path / "route.m"
    source.write_text(r'''
#import <CoreAudio/CoreAudio.h>
#import <Foundation/Foundation.h>
static AudioDeviceID fixtureDevice = 11;
static dispatch_queue_t events;
static AudioObjectPropertyListenerBlock notify;
static dispatch_semaphore_t ready;
static OSStatus observe(AudioObjectID object, const AudioObjectPropertyAddress *address,
                        dispatch_queue_t queue, AudioObjectPropertyListenerBlock listener) {
    assert(object == kAudioObjectSystemObject);
    assert(address->mSelector == kAudioHardwarePropertyDefaultOutputDevice);
    events = queue;
    notify = listener;
    dispatch_semaphore_signal(ready);
    return noErr;
}
#define AudioObjectAddPropertyListenerBlock observe
#define AudioObjectGetPropertyData(obj, addr, n, data, size, out) (*(out) = fixtureDevice, noErr)
#import "audio_output.h"

static void change(AudioDeviceID next) {
    dispatch_sync(events, ^{
        fixtureDevice = next;
        notify(1, &KHDefaultOutput);
    });
}

int main(void) {
    @autoreleasepool {
        ready = dispatch_semaphore_create(0);
        KHWatchDefaultOutput(NSProcessInfo.processInfo.arguments);
        if (dispatch_semaphore_wait(ready, dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC))) return 2;
        change(11); // Duplicate notification.
        usleep(300000);
        change(kAudioObjectUnknown);
        usleep(300000);
        change(22);
        change(33);
        change(33);
        usleep(300000);
        change(33);
        usleep(300000);
        change(11);
        usleep(300000);
        dispatch_sync(events, ^{});
        return 0;
    }
}
''')
    binary = tmp_path / "route"
    include = Path(__file__).resolve().parents[1] / "native/player"
    subprocess.run(["xcrun", "clang", "-fobjc-arc", "-fblocks", "-I", include, source,
                    "-framework", "Foundation", "-framework", "CoreAudio", "-o", binary], check=True)
    with tempfile.TemporaryDirectory(dir="/tmp") as directory, socket.socket(socket.AF_UNIX) as server:
        path = str(Path(directory) / "mpv.sock")
        server.bind(path)
        server.listen()
        server.settimeout(.2)
        args = [binary, "--input-ipc-server=" + path]
        assert subprocess.run([*args, "--audio-device=coreaudio/fixed"], timeout=5).returncode == 2
        subprocess.run(args, timeout=6, check=True)
        for _ in range(2):
            with server.accept()[0] as connection:
                assert json.loads(connection.recv(256)) == {"command": ["ao-reload"]}
        with pytest.raises(TimeoutError):
            server.accept()
