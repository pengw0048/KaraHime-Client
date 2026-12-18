// Exercise the same audio callback and consumer without enumerating a real microphone.
#define wmain microphone_main
#include "../native/windows/microphone.cpp"
#undef wmain
#include <cassert>
#include <fstream>

int main() {
    recordingRoot = fs::current_path();
    auto path = (recordingRoot / L"测试录音.wav").u8string();
    assert(!fs::exists(fs::u8path(path)));
    beginCapture(encode(path.data(), DWORD(path.size())));
    assert(recording);
    std::array<float, Block> input;
    std::array<float, Block*2> output;
    input.fill(.25f);
    audio(nullptr, output.data(), input.data(), Block);
    assert(output[0] == 0 && ring[0].voice[0] == .25f);
    muted = false;
    volume = .5f;
    audio(nullptr, output.data(), input.data(), Block);
    assert(output[0] == .125f && ring[1].dry[0] == .25f);
    std::thread worker(consume);
    while (readPos != 2) Sleep(2);
    running = false;
    worker.join();
    // The consumer is stopped, so the last complete packet is still queued.
    audio(nullptr, output.data(), input.data(), Block);
    stopCapture(false);
    assert(capture["finalized"] && !capture["interrupted"] && frames == 2*Block);
    assert(capture["end_monotonic_ns"].get<uint64_t>() - capture["start_monotonic_ns"].get<uint64_t>() == 40000000);
    assert(fs::file_size(fs::u8path(path)) >= Block * sizeof(float));
    // Pass the native timestamp contract and real PCM to the installed client's replay test.
    fs::rename(fs::u8path(path), "dist/windows/take.wav");
    std::ofstream("dist/windows/take.json") << capture.dump();
    auto packet = encode(input.data(), sizeof input);
    assert(decode(packet).size() == sizeof input);
    std::cout << "Verified WASAPI callback, mute, gain, PCM framing and recording" << std::endl;
}
