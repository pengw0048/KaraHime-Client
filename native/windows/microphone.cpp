// WASAPI shared mode. Only the callback touches the delay lines. Disk and pipe I/O
// run on the consumer thread and a full queue never stalls the monitor.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define MA_ENABLE_ONLY_SPECIFIC_BACKENDS
#define MA_ENABLE_WASAPI
#define MA_NO_ENGINE
#define MA_NO_RESOURCE_MANAGER
#define MA_NO_NODE_GRAPH
#define MA_NO_GENERATION
#define MA_NO_FLAC
#define MA_NO_MP3
#define MINIAUDIO_IMPLEMENTATION
#include "miniaudio.h"
#ifndef MA_HAS_WAV
#error WAV support is required for recording
#endif
#include <windows.h>
#include <wincrypt.h>
#include <algorithm>
#include <array>
#include <atomic>
#include <filesystem>
#include <iostream>
#include <mutex>
#include <sstream>
#include <thread>
#include "json.hpp"

using json = nlohmann::json;
namespace fs = std::filesystem;
constexpr int Rate = 48000, Block = 960, Slots = 64;
static std::atomic<bool> muted{true}, scoring{false}, running{true}, lost{false};
static std::atomic<float> gain{1}, volume{1}, wet{0}, delay{0};
static std::atomic<unsigned> writePos{0}, readPos{0}, drops{0};
static std::mutex io;
static json capture = nullptr;
static ma_encoder writer{};
static bool recording = false;
static unsigned startSlot, startDrops;
static std::uint64_t frames;
static fs::path recordingRoot;

struct Packet {
    float dry[Block], voice[Block];
    double start;
};
static Packet ring[Slots];
static std::string utf8(const wchar_t* s) {
    return fs::path(s).u8string();
}
static int identifier(const std::string& uid) {
    unsigned h = 2166136261u;
    for (unsigned char c : uid) h = (h ^ c) * 16777619u;
    return int(h % 2147483646u + 1);
}
static void send(const json& msg) {
    std::cout << msg.dump() << std::endl;
}
static std::string encode(const void* input, DWORD count) {
    DWORD size = 0;
    DWORD flags = CRYPT_STRING_BASE64 | CRYPT_STRING_NOCRLF;
    auto data = static_cast<const BYTE*>(input);
    CryptBinaryToStringA(data, count, flags, nullptr, &size);
    std::string text(size, 0);
    CryptBinaryToStringA(data, count, flags, text.data(), &size);
    text.resize(size);
    return text;
}
static std::string decode(const std::string& text) {
    std::string result(text.size(), 0);
    DWORD size = DWORD(result.size());
    if (!CryptStringToBinaryA(text.data(), DWORD(text.size()), CRYPT_STRING_BASE64,
                              (BYTE*)result.data(), &size, nullptr, nullptr)) return {};
    result.resize(size);
    return result;
}

static void audio(ma_device*, void* out, const void* in, ma_uint32 n) {
    static float line[Rate] = {}, echo[Rate] = {};
    static unsigned t = 0, offset = 0;
    static Packet part{};
    auto src = static_cast<const float*>(in);
    auto dest = static_cast<float*>(out);
    const float level = gain.load(), monitor = muted ? 0.f : volume.load(), mix = wet / 100.f;
    const int lag = int(delay * 48);
    for (unsigned i = 0; i < n; ++i) {
        if (!offset) part.start = GetTickCount64() * .001 - (n - i) / double(Rate);
        float sample = src ? src[i] : 0.f;
        float tail = .55f * echo[(t+Rate-1973)%Rate] + .45f * echo[(t+Rate-3271)%Rate];
        echo[t] = sample + tail * .56f;
        line[t] = std::clamp(level * (sample + mix * tail * .48f), -1.f, 1.f);
        part.dry[offset] = sample;
        part.voice[offset] = line[(t+Rate-lag)%Rate];
        dest[2*i] = dest[2*i+1] = part.voice[offset] * monitor;
        t = (t+1)%Rate;
        if (++offset == Block) {
            unsigned pos = writePos.load();
            if (pos - readPos < Slots) {
                ring[pos%Slots] = part;
                writePos.store(pos+1);
            } else ++drops;
            offset = 0;
        }
    }
}

static void finish(bool interrupted) {
    if (!recording) return;
    recording = false;
    ma_encoder_uninit(&writer);
    capture["recording"] = false;
    capture["finalized"] = frames > 0;
    capture["interrupted"] = interrupted || drops != startDrops;
    capture["frames"] = frames;
    capture["end_monotonic_ns"] = capture["start_monotonic_ns"].get<std::uint64_t>() + frames * 1000000000ULL / Rate;
}
// Called with io held. The callback cannot reuse a slot until readPos advances.
static void writePacket(unsigned pos) {
    auto& part = ring[pos%Slots];
    if (recording && drops != startDrops) {
        finish(true);
        capture["interruption_reason"] = "capture_overrun";
        send({{"event","capture"}, {"capture",capture}});
    }
    if (recording && int(pos-startSlot) >= 0) {
        if (!frames) capture["start_monotonic_ns"] = std::uint64_t(part.start * 1e9);
        ma_uint64 written = 0;
        if (ma_encoder_write_pcm_frames(&writer, part.voice, Block, &written) != MA_SUCCESS || written != Block)
        {
            finish(true);
            capture["interruption_reason"] = "file_write_failed";
            send({{"event","capture"}, {"capture",capture}});
        } else frames += written;
    }
}

static void stopCapture(bool interrupted) {
    // A stop command can reach the writer before already published packets.
    // Leave readPos to the consumer so these packets still reach scoring.
    const unsigned end = writePos.load();
    for (unsigned pos = readPos.load(); recording && pos != end; ++pos) writePacket(pos);
    finish(interrupted);
}

static void consume() {
    while (running) {
        unsigned pos = readPos.load();
        if (pos == writePos.load()) { Sleep(2); continue; }
        auto& part = ring[pos%Slots];
        {
            std::lock_guard<std::mutex> lock(io);
            writePacket(pos);
            if (scoring) {
                float pitch[Block/3];
                for (int i = 0; i < Block; i+=3)
                    pitch[i/3] = (part.dry[i] + part.dry[i+1] + part.dry[i+2]) / 3.f;
                send({{"event","pitch"}, {"start",part.start}, {"pcm",encode(pitch, sizeof pitch)}});
            }
            readPos.store(pos+1);
        }
    }
}

static void beginCapture(const std::string& encoded) {
    fs::path path = fs::u8path(decode(encoded));
    if (recording || !path.is_absolute() || path.extension() != ".wav" || fs::exists(path)) return;
    auto relative = fs::relative(path, recordingRoot);
    if (relative.empty() || *relative.begin() == "..") return;
    auto config = ma_encoder_config_init(ma_encoding_format_wav, ma_format_f32, 1, Rate);
    if (ma_encoder_init_file_w(path.c_str(), &config, &writer) != MA_SUCCESS) return;
    frames = 0;
    startSlot = writePos + 1;
    startDrops = drops;
    capture = {{"path",path.u8string()}, {"recording",true}, {"finalized",false}, {"frames",0},
               {"sample_rate_hz",Rate}, {"start_monotonic_ns",GetTickCount64()*1000000ULL}};
    recording = true;
}

static void status(const std::string& event, const std::string& cmd, int input, int output) {
    send({{"event",lost ? "route_changed" : event},{"command",cmd},{"running",!lost},
          {"muted",muted.load()},{"gain",gain.load()},{"monitor_gain",volume.load()},
          {"reverb",wet.load()},{"delay_ms",delay.load()},{"input_device_id",input},
          {"output_device_id",output},{"pitch_streaming",scoring.load()},{"capture",capture}});
}
static int monitor(ma_context* context, ma_device_id* input, ma_device_id* output, int in, int out) {
    ma_device dev;
    auto config = ma_device_config_init(ma_device_type_duplex);
    config.sampleRate = Rate;
    config.periodSizeInMilliseconds = 5;
    config.capture.pDeviceID = input;
    config.playback.pDeviceID = output;
    config.capture.format = config.playback.format = ma_format_f32;
    config.capture.channels = 1;
    config.playback.channels = 2;
    config.wasapi.noAutoStreamRouting = MA_TRUE;
    config.dataCallback = audio;
    config.notificationCallback = [](const ma_device_notification* n) {
        if (n->type == ma_device_notification_type_stopped || n->type == ma_device_notification_type_rerouted) {
            muted = true;
            lost = true;
        }
    };
    if (ma_device_init(context, &config, &dev) != MA_SUCCESS) return 3;
    if (ma_device_start(&dev) != MA_SUCCESS) { ma_device_uninit(&dev); return 4; }
    status("started", "", in, out);
    std::thread consumer(consume);
    std::string line;
    while (std::getline(std::cin, line)) {
        std::istringstream words(line);
        std::string cmd, value;
        words >> cmd >> value;
        if (cmd == "quit" || lost) break;
        std::lock_guard<std::mutex> lock(io);
        try {
            if (cmd == "mute") muted = true;
            if (cmd == "unmute") muted = false;
            if (cmd == "pitch_start" || cmd == "pitch_stop") scoring = cmd == "pitch_start";
            if (cmd == "gain") gain = std::clamp(std::stof(value),0.f,1.f);
            if (cmd == "monitor_gain") volume = std::clamp(std::stof(value),0.f,1.f);
            if (cmd == "reverb") wet = std::clamp(std::stof(value),0.f,100.f);
            if (cmd == "delay") delay = std::clamp(std::stof(value),0.f,250.f);
            if (cmd == "record_start") beginCapture(value);
            if (cmd == "record_stop" && recording) {
                stopCapture(!value.empty());
                if (!value.empty()) capture["interruption_reason"] = value;
            }
            status("state",cmd,in,out);
        } catch (...) { break; }
    }
    muted = true;
    running = false;
    consumer.join();
    stopCapture(true);
    if (lost) status("route_changed", "", in, out);
    ma_device_uninit(&dev);
    return 0;
}

int wmain(int argc, wchar_t** argv) {
    try {
        if (argc < 2) return 1;
        auto opt = [&](std::wstring flag, std::string def="0") {
            for (int i=1; i+1<argc; ++i) if (argv[i]==flag) return utf8(argv[i+1]);
            return def;
        };
        std::wstring mode = argv[1];
        ma_context context;
        ma_backend backend = ma_backend_wasapi;
        if (ma_context_init(&backend,1,nullptr,&context) != MA_SUCCESS) return 2;
        ma_device_info *outputs=nullptr,*inputs=nullptr;
        ma_uint32 ni=0,no=0;
        if (ma_context_get_devices(&context,&outputs,&no,&inputs,&ni) != MA_SUCCESS) return 2;
        json list = {{"mode","list_only"},{"audio_started",false},{"devices",json::array()}};
        int in = std::stoi(opt(L"--input")), out = std::stoi(opt(L"--output"));
        ma_device_id *captureId=nullptr, *renderId=nullptr;
        for (int source=0; source<2; ++source) {
            for (unsigned i=0; i<(source?ni:no); ++i) {
                auto& dev=(source?inputs:outputs)[i];
                std::string uid = utf8(dev.id.wasapi);
                int id = identifier(uid);
                if (mode == (source?L"--resolve-input":L"--resolve-output") && argc==3 && id==_wtoi(argv[2])) {
                    send({{"device_id",id},{"uid",uid}});
                    return 0;
                }
                if (source && id==in) captureId=&dev.id;
                if (!source && id==out) renderId=&dev.id;
                if (dev.isDefault) list[source?"default_input_device_id":"default_output_device_id"] = id;
                list["devices"].push_back({{"id",id},{"name",dev.name},{"transport","WASAPI"},
                    {"input",{{"channels",source?1:0}}},{"output",{{"channels",source?0:2}}}});
            }
        }
        int rc=0;
        if (mode==L"--list") send(list);
        else if (mode==L"--monitor" && captureId && renderId) {
            gain=std::stof(opt(L"--gain","1"));
            volume=std::stof(opt(L"--monitor-gain","1"));
            wet=std::stof(opt(L"--reverb"));
            delay=std::stof(opt(L"--delay"));
            recordingRoot=fs::u8path(opt(L"--recording-root"));
            rc=monitor(&context,captureId,renderId,in,out);
        } else rc=1;
        ma_context_uninit(&context);
        return rc;
    } catch (...) { return 1; }
}
