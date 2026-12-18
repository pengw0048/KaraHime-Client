// A standalone microphone monitor. Device enumeration never starts audio or
// requests permission. Monitoring is explicitly selected and starts muted.
// Apple API references:
// https://developer.apple.com/documentation/avfaudio/avaudioinputnode
// https://developer.apple.com/documentation/audiotoolbox/kaudiooutputunitproperty_currentdevice

import Foundation
import AVFoundation
import AudioToolbox
import CoreAudio
import Darwin

private let outputLock = NSLock()

struct ProbeFailure: Error, CustomStringConvertible {
    let description: String
    init(_ description: String) { self.description = description }
}

func address(_ selector: AudioObjectPropertySelector,
             _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal) -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress(mSelector: selector, mScope: scope, mElement: kAudioObjectPropertyElementMain)
}

func scalar<T>(_ device: AudioObjectID, _ selector: AudioObjectPropertySelector,
               _ initial: T, scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal) -> T? {
    var property = address(selector, scope)
    guard AudioObjectHasProperty(device, &property) else { return nil }
    var size = UInt32(MemoryLayout<T>.size)
    var value = initial
    let status = withUnsafeMutablePointer(to: &value) {
        AudioObjectGetPropertyData(device, &property, 0, nil, &size, $0)
    }
    return status == noErr ? value : nil
}

func stringProperty(_ device: AudioDeviceID, _ selector: AudioObjectPropertySelector) -> String? {
    var property = address(selector)
    var value: Unmanaged<CFString>? = nil
    var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
    let status = AudioObjectGetPropertyData(device, &property, 0, nil, &size, &value)
    return status == noErr ? (value?.takeRetainedValue() as String?) : nil
}

func deviceName(_ device: AudioDeviceID) -> String {
    stringProperty(device, kAudioObjectPropertyName) ?? "Unnamed device"
}

func channelCount(_ device: AudioDeviceID, scope: AudioObjectPropertyScope) -> UInt32 {
    var property = address(kAudioDevicePropertyStreamConfiguration, scope)
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(device, &property, 0, nil, &size) == noErr, size > 0 else { return 0 }
    let storage = UnsafeMutableRawPointer.allocate(byteCount: Int(size), alignment: MemoryLayout<AudioBufferList>.alignment)
    defer { storage.deallocate() }
    guard AudioObjectGetPropertyData(device, &property, 0, nil, &size, storage) == noErr else { return 0 }
    let buffers = UnsafeMutableAudioBufferListPointer(storage.assumingMemoryBound(to: AudioBufferList.self))
    return buffers.reduce(0) { $0 + $1.mNumberChannels }
}

func allDevices() throws -> [AudioDeviceID] {
    var property = address(kAudioHardwarePropertyDevices)
    var size: UInt32 = 0
    let system = AudioObjectID(kAudioObjectSystemObject)
    guard AudioObjectGetPropertyDataSize(system, &property, 0, nil, &size) == noErr else {
        throw ProbeFailure("Unable to enumerate CoreAudio devices")
    }
    if size == 0 { return [] }
    var devices = [AudioDeviceID](repeating: 0, count: Int(size) / MemoryLayout<AudioDeviceID>.size)
    let status = devices.withUnsafeMutableBytes {
        AudioObjectGetPropertyData(system, &property, 0, nil, &size, $0.baseAddress!)
    }
    guard status == noErr else { throw ProbeFailure("Unable to read CoreAudio devices: OSStatus \(status)") }
    return devices
}

func transportName(_ transport: UInt32?) -> String {
    switch transport {
    case kAudioDeviceTransportTypeUSB: return "USB"
    case kAudioDeviceTransportTypeHDMI: return "HDMI"
    case kAudioDeviceTransportTypeDisplayPort: return "DisplayPort"
    case kAudioDeviceTransportTypeBuiltIn: return "Built-in"
    case kAudioDeviceTransportTypeBluetooth, kAudioDeviceTransportTypeBluetoothLE: return "Bluetooth"
    case kAudioDeviceTransportTypeAggregate: return "Aggregate"
    case kAudioDeviceTransportTypeVirtual: return "Virtual"
    default: return "Other"
    }
}

func authorizationName() -> String {
    switch AVCaptureDevice.authorizationStatus(for: .audio) {
    case .authorized: return "authorized"
    case .notDetermined: return "not_determined"
    case .denied: return "denied"
    case .restricted: return "restricted"
    @unknown default: return "unknown"
    }
}

func timingReport(_ device: AudioDeviceID, scope: AudioObjectPropertyScope) -> [String: Any] {
    let sampleRate = scalar(device, kAudioDevicePropertyNominalSampleRate, Float64(0))
    return [
        "channels": channelCount(device, scope: scope),
        "nominal_sample_rate_hz": sampleRate as Any? ?? NSNull(),
        "buffer_frames": scalar(device, kAudioDevicePropertyBufferFrameSize, UInt32(0)) as Any? ?? NSNull(),
        "driver_device_latency_frames": scalar(device, kAudioDevicePropertyLatency, UInt32(0), scope: scope) as Any? ?? NSNull(),
        "driver_safety_offset_frames": scalar(device, kAudioDevicePropertySafetyOffset, UInt32(0), scope: scope) as Any? ?? NSNull(),
    ]
}

func deviceReport(_ device: AudioDeviceID) -> [String: Any] {
    ["id": device, "name": deviceName(device),
     "transport": transportName(scalar(device, kAudioDevicePropertyTransportType, UInt32(0))),
     "input": timingReport(device, scope: kAudioObjectPropertyScopeInput),
     "output": timingReport(device, scope: kAudioObjectPropertyScopeOutput)]
}

func emit(_ value: [String: Any]) throws {
    var data = try JSONSerialization.data(withJSONObject: value, options: [.sortedKeys])
    data.append(0x0a)
    outputLock.lock()
    defer { outputLock.unlock() }
    FileHandle.standardOutput.write(data)
}

func setDevice(_ unit: AudioUnit, _ device: AudioDeviceID) throws {
    var selected = device
    let status = AudioUnitSetProperty(unit, kAudioOutputUnitProperty_CurrentDevice,
                                     kAudioUnitScope_Global, 0, &selected, UInt32(MemoryLayout<AudioDeviceID>.size))
    guard status == noErr else { throw ProbeFailure("Per-process device selection failed: OSStatus \(status)") }
}

func currentDevice(_ unit: AudioUnit) throws -> AudioDeviceID {
    var device: AudioDeviceID = 0
    var size = UInt32(MemoryLayout<AudioDeviceID>.size)
    let status = AudioUnitGetProperty(unit, kAudioOutputUnitProperty_CurrentDevice, kAudioUnitScope_Global, 0, &device, &size)
    guard status == noErr else { throw ProbeFailure("Unable to verify the selected route: OSStatus \(status)") }
    return device
}

func verifyRoute(_ inputUnit: AudioUnit, _ outputUnit: AudioUnit, input: AudioDeviceID, output: AudioDeviceID) throws {
    guard try currentDevice(inputUnit) == input, try currentDevice(outputUnit) == output else {
        throw ProbeFailure("The engine did not retain both explicit devices; monitoring stopped without changing system defaults")
    }
}

func aggregateMembers(_ device: AudioDeviceID) throws -> [String] {
    var property = address(kAudioAggregateDevicePropertyFullSubDeviceList)
    var value: Unmanaged<CFArray>?
    var size = UInt32(MemoryLayout<Unmanaged<CFArray>?>.size)
    guard AudioObjectGetPropertyData(device, &property, 0, nil, &size, &value) == noErr,
          let list = value?.takeRetainedValue() as? [String] else {
        throw ProbeFailure("Unable to verify private aggregate membership")
    }
    return list
}

func privateAggregateDescription(inputUID: String, outputUID: String) -> [String: Any] {
    [
        kAudioAggregateDeviceNameKey: "KaraHime private microphone route",
        kAudioAggregateDeviceUIDKey: "local.karoki.monitor.\(UUID().uuidString)",
        kAudioAggregateDeviceIsPrivateKey: 1,
        // Stacked mode exposes an output-only device on current macOS, even
        // with a duplex USB microphone. Preserve all input/output streams;
        // the explicit output channel map silences unused microphone outputs.
        kAudioAggregateDeviceIsStackedKey: 0,
        kAudioAggregateDeviceMainSubDeviceKey: outputUID,
        kAudioAggregateDeviceSubDeviceListKey: [
            [kAudioSubDeviceUIDKey: inputUID, kAudioSubDeviceDriftCompensationKey: 1],
            [kAudioSubDeviceUIDKey: outputUID, kAudioSubDeviceDriftCompensationKey: 0],
        ],
    ]
}

func privateAggregate(inputUID: String, outputUID: String) throws -> AudioDeviceID {
    let description = privateAggregateDescription(inputUID: inputUID, outputUID: outputUID)
    var device: AudioDeviceID = 0
    let result = AudioHardwareCreateAggregateDevice(description as CFDictionary, &device)
    guard result == noErr, device != 0 else {
        throw ProbeFailure("Private microphone/output aggregate creation failed: OSStatus \(result)")
    }
    guard try aggregateMembers(device) == [inputUID, outputUID] else {
        AudioHardwareDestroyAggregateDevice(device)
        throw ProbeFailure("Private aggregate stream order was not retained")
    }
    return device
}

func setChannelMap(_ unit: AudioUnit, _ map: [Int32], scope: AudioUnitScope, bus: AudioUnitElement) throws {
    let result = map.withUnsafeBytes {
        AudioUnitSetProperty(unit, kAudioOutputUnitProperty_ChannelMap, scope, bus, $0.baseAddress!, UInt32($0.count))
    }
    guard result == noErr else { throw ProbeFailure("Explicit channel mapping failed: OSStatus \(result)") }
}

func verifyChannelMap(_ unit: AudioUnit, _ expected: [Int32], scope: AudioUnitScope, bus: AudioUnitElement) throws {
    var size: UInt32 = 0
    guard AudioUnitGetPropertyInfo(unit, kAudioOutputUnitProperty_ChannelMap, scope, bus, &size, nil) == noErr,
          size == expected.count * MemoryLayout<Int32>.size else {
        throw ProbeFailure("Explicit channel map size was not retained")
    }
    var actual = [Int32](repeating: -1, count: expected.count)
    let status = actual.withUnsafeMutableBytes {
        AudioUnitGetProperty(unit, kAudioOutputUnitProperty_ChannelMap, scope, bus, $0.baseAddress!, &size)
    }
    guard status == noErr, actual == expected else { throw ProbeFailure("Explicit channel map was not retained") }
}

// Streams the dry input as 16 kHz mono float32 for live pitch scoring. Each packet is a
// little-endian header (host seconds of the first sample: Float64, sample count: UInt32,
// reserved: UInt32) followed by at most 120 samples, so every write fits PIPE_BUF and stays
// whole; a full pipe drops packets instead of blocking.
final class PitchStream: @unchecked Sendable {
    private let descriptor: Int32
    private let format = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 16000, channels: 1, interleaved: false)!
    private var converter: AVAudioConverter?
    private var timebase = mach_timebase_info_data_t()

    init(descriptor: Int32) {
        self.descriptor = descriptor
        _ = fcntl(descriptor, F_SETFL, fcntl(descriptor, F_GETFL) | O_NONBLOCK)
        mach_timebase_info(&timebase)
    }

    func append(_ buffer: AVAudioPCMBuffer, at time: AVAudioTime) {
        guard buffer.frameLength > 0, time.isHostTimeValid else { return }
        if converter == nil || converter?.inputFormat != buffer.format {
            converter = AVAudioConverter(from: buffer.format, to: format)
            converter?.downmix = true  // mix every input channel; the mic may sit on any of them
        }
        guard let converter else { return }
        let capacity = AVAudioFrameCount(Double(buffer.frameLength) * 16000 / buffer.format.sampleRate) + 32
        guard let output = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: capacity) else { return }
        var consumed = false
        var error: NSError?
        converter.convert(to: output, error: &error) { _, status in
            if consumed { status.pointee = .noDataNow; return nil }
            consumed = true
            status.pointee = .haveData
            return buffer
        }
        guard error == nil, output.frameLength > 0, let samples = output.floatChannelData?[0] else { return }
        let start = Double(time.hostTime) * Double(timebase.numer) / Double(timebase.denom) / 1e9
        var offset = 0
        while offset < Int(output.frameLength) {
            var seconds = start + Double(offset) / 16000
            var count = UInt32(min(120, Int(output.frameLength) - offset)), reserved = UInt32(0)
            var packet = Data(capacity: 16 + Int(count) * 4)
            packet.append(Data(bytes: &seconds, count: 8))
            packet.append(Data(bytes: &count, count: 4))
            packet.append(Data(bytes: &reserved, count: 4))
            packet.append(Data(bytes: samples + offset, count: Int(count) * 4))
            packet.withUnsafeBytes { raw in _ = Darwin.write(descriptor, raw.baseAddress, raw.count) }
            offset += Int(count)
        }
    }
}

final class ChannelRecorder: @unchecked Sendable {
    private let lock = NSLock()
    private let writer = DispatchQueue(label: "local.karoki.mic-file-writer")
    private var file: AVAudioFile?
    private var metadata: [String: Any] = ["recording": false]

    func snapshot() -> [String: Any] {
        lock.lock(); defer { lock.unlock() }
        return metadata
    }

    func start(path: URL, root: URL, format: AVAudioFormat) throws {
        // Foundation can resolve an existing directory alias while retaining
        // the alias prefix for a nonexistent file. Canonicalize the parent
        // first so a new internal file receives the same containment check.
        let candidate = path.standardizedFileURL
        let resolved = candidate.deletingLastPathComponent().resolvingSymlinksInPath()
            .appendingPathComponent(candidate.lastPathComponent).standardizedFileURL
        let directory = root.resolvingSymlinksInPath().standardizedFileURL
        guard resolved.path.hasPrefix(directory.path + "/"), ["wav", "caf"].contains(resolved.pathExtension.lowercased()),
              !FileManager.default.fileExists(atPath: resolved.path), format.commonFormat == .pcmFormatFloat32,
              !format.isInterleaved else {
            throw ProbeFailure("Recording requires a new internal PCM WAV/CAF destination")
        }
        let settings: [String: Any] = [AVFormatIDKey: kAudioFormatLinearPCM, AVSampleRateKey: format.sampleRate,
                                       AVNumberOfChannelsKey: format.channelCount, AVLinearPCMBitDepthKey: 32,
                                       AVLinearPCMIsFloatKey: true, AVLinearPCMIsNonInterleaved: false]
        lock.lock(); defer { lock.unlock() }
        guard file == nil else { throw ProbeFailure("This microphone is already recording") }
        file = try AVAudioFile(forWriting: resolved, settings: settings, commonFormat: .pcmFormatFloat32, interleaved: false)
        metadata = ["recording": true, "path": resolved.path, "frames": Int64(0), "sample_rate_hz": format.sampleRate,
                    "channels": format.channelCount, "start_monotonic_ns": NSNull(), "end_monotonic_ns": NSNull(),
                    "interrupted": false, "finalized": false, "capture_stage": "post_gain_reverb_delay_pre_monitor_mute"]
    }

    func append(_ buffer: AVAudioPCMBuffer, at time: AVAudioTime) {
        lock.lock()
        guard let target = file, buffer.frameLength > 0,
              let source = buffer.floatChannelData,
              let copied = AVAudioPCMBuffer(pcmFormat: buffer.format, frameCapacity: buffer.frameLength),
              let destination = copied.floatChannelData else { lock.unlock(); return }
        copied.frameLength = buffer.frameLength
        for channel in 0..<Int(buffer.format.channelCount) {
            memcpy(destination[channel], source[channel], Int(buffer.frameLength) * MemoryLayout<Float>.size)
        }
        if metadata["start_monotonic_ns"] is NSNull {
            let host = time.isHostTimeValid ? time.hostTime : mach_absolute_time()
            metadata["start_monotonic_ns"] = AudioConvertHostTimeToNanos(host)
            metadata["start_host_time_ns"] = AudioConvertHostTimeToNanos(host)
            metadata["start_host_time"] = host
            metadata["start_sample_time"] = time.isSampleTimeValid ? time.sampleTime : 0
            metadata["timestamp_source"] = time.isHostTimeValid ? "AVAudioTime.hostTime" : "callback_monotonic_fallback"
        }
        writer.async { [self] in
            do {
                try target.write(from: copied)
                lock.lock()
                metadata["frames"] = (metadata["frames"] as? Int64 ?? 0) + Int64(copied.frameLength)
                lock.unlock()
            } catch {
                lock.lock()
                metadata["interrupted"] = true
                metadata["interruption_reason"] = "file_write_failed"
                lock.unlock()
            }
        }
        lock.unlock()
    }

    func stop(reason: String? = nil) -> [String: Any] {
        lock.lock()
        let target = file
        file = nil
        lock.unlock()
        writer.sync {}
        lock.lock(); defer { lock.unlock() }
        if target != nil {
            metadata["recording"] = false
            metadata["finalized"] = true
            if let reason {
                metadata["interrupted"] = true
                metadata["interruption_reason"] = reason
            }
            if let start = metadata["start_monotonic_ns"] as? UInt64,
               let frames = metadata["frames"] as? Int64, let rate = metadata["sample_rate_hz"] as? Double {
                metadata["end_monotonic_ns"] = start + UInt64(Double(frames) / rate * 1_000_000_000)
                metadata["end_host_time_ns"] = metadata["end_monotonic_ns"]
            }
        }
        return metadata
    }
}

func supportsMonitorOutput(_ transport: String, channels: UInt32) -> Bool {
    ["Built-in", "USB", "HDMI", "DisplayPort", "Bluetooth"].contains(transport) && channels > 0
}

func supportsMonitorInput(_ transport: String, channels: UInt32) -> Bool {
    ["Built-in", "USB", "Bluetooth"].contains(transport) && channels > 0
}

func monitorOutputVolume(_ gain: Float, muted: Bool) -> Float {
    muted ? 0 : gain
}

func monitorChannelLayout(inputChannels: UInt32, inputDeviceOutputChannels: UInt32,
                          outputDeviceInputChannels: UInt32, outputChannels: UInt32,
                          sharedDevice: Bool) -> (hardwareInputChannels: UInt32, inputMap: [Int32], outputMap: [Int32]) {
    // A duplex output may contribute unused input channels to an aggregate.
    // Only the first two inputs of the selected device reach the engine.
    // Count all physical channels when verifying the aggregate layout.
    let outputOffset = sharedDevice ? 0 : inputDeviceOutputChannels
    let hardwareInputs = inputChannels + (sharedDevice ? 0 : outputDeviceInputChannels)
    var outputMap = [Int32](repeating: -1, count: Int(outputOffset + outputChannels))
    for channel in 0..<min(UInt32(2), outputChannels) { outputMap[Int(outputOffset + channel)] = Int32(channel) }
    return (hardwareInputs, (0..<min(2, inputChannels)).map { Int32($0) }, outputMap)
}

func connectMonitorEffects(engine: AVAudioEngine, gainMixer: AVAudioMixerNode,
                           reverb: AVAudioUnitReverb, delay: AVAudioUnitDelay,
                           monitorMixer: AVAudioMixerNode, inputFormat: AVAudioFormat) throws -> AVAudioFormat {
    // The native delay/reverb chain requires stereo on macOS. AVAudioMixerNode
    // supplies the conversion from a mono microphone without custom DSP.
    guard let format = AVAudioFormat(standardFormatWithSampleRate: inputFormat.sampleRate, channels: 2) else {
        throw ProbeFailure("The selected input did not provide a usable effect format")
    }
    if inputFormat.channelCount == 2 {
        // A selected device is one singer. Fold both inputs into the center so
        // either physical jack feeds both speakers and the stereo recording.
        guard let mono = AVAudioFormat(standardFormatWithSampleRate: format.sampleRate, channels: 1) else {
            throw ProbeFailure("The selected input did not provide a usable mono format")
        }
        let center = AVAudioMixerNode()
        engine.attach(center)
        engine.connect(gainMixer, to: center, format: mono)
        engine.connect(center, to: reverb, format: format)
        // The mono conversion sums both inputs at 0.707 each. Two in-phase
        // inputs then match a mono device; a single input plays at half level.
        center.outputVolume = Float(0.5).squareRoot()
    } else {
        engine.connect(gainMixer, to: reverb, format: format)
    }
    engine.connect(reverb, to: delay, format: format)
    engine.connect(delay, to: monitorMixer, format: format)
    return format
}

struct MonitorSettings {
    var gain: Float = 1
    var monitorGain: Float = 1
    var reverb: Float = 0
    var delayMilliseconds: Double = 0
}

func applyDelay(_ unit: AVAudioUnitDelay, milliseconds: Double) {
    unit.delayTime = milliseconds / 1000
    unit.wetDryMix = milliseconds > 0 ? 100 : 0
    unit.bypass = milliseconds == 0
}

@MainActor
func monitor(input: AudioDeviceID, output: AudioDeviceID, recordingRoot: URL, pitchDescriptor: Int32?,
             initial: MonitorSettings) async throws {
    let devices = try allDevices()
    guard devices.contains(input), devices.contains(output),
          supportsMonitorInput(transportName(scalar(input, kAudioDevicePropertyTransportType, UInt32(0))),
                               channels: channelCount(input, scope: kAudioObjectPropertyScopeInput)),
          supportsMonitorOutput(transportName(scalar(output, kAudioDevicePropertyTransportType, UInt32(0))),
                                channels: channelCount(output, scope: kAudioObjectPropertyScopeOutput)),
          channelCount(input, scope: kAudioObjectPropertyScopeInput) > 0,
          channelCount(output, scope: kAudioObjectPropertyScopeOutput) > 0,
          let inputUID = stringProperty(input, kAudioDevicePropertyDeviceUID),
          let outputUID = stringProperty(output, kAudioDevicePropertyDeviceUID) else {
        throw ProbeFailure("Select available physical input and output devices from --list")
    }
    switch AVCaptureDevice.authorizationStatus(for: .audio) {
    case .authorized: break
    case .notDetermined:
        guard await AVCaptureDevice.requestAccess(for: .audio) else { throw ProbeFailure("Microphone permission was not granted") }
    default: throw ProbeFailure("Microphone permission is denied or restricted; authorize it in macOS before monitoring")
    }

    // A process-private, nonpersistent aggregate gives AVAudioEngine one I/O
    // device while preserving the two explicit physical routes. CoreAudio,
    // rather than custom DSP, handles drift between physical device clocks.
    // A single duplex device already shares a clock and needs no aggregate.
    let sharedDevice = input == output
    let inputDeviceOutputChannels = channelCount(input, scope: kAudioObjectPropertyScopeOutput)
    let ioDevice = sharedDevice ? input : try privateAggregate(inputUID: inputUID, outputUID: outputUID)
    defer { if !sharedDevice { AudioHardwareDestroyAggregateDevice(ioDevice) } }
    let engine = AVAudioEngine()
    let inputNode = engine.inputNode
    let outputNode = engine.outputNode
    let monitorMixer = engine.mainMixerNode
    let gainMixer = AVAudioMixerNode()
    let reverbUnit = AVAudioUnitReverb()
    let delayUnit = AVAudioUnitDelay()
    let recorder = ChannelRecorder()
    monitorMixer.outputVolume = 0
    gainMixer.outputVolume = initial.gain
    reverbUnit.loadFactoryPreset(.mediumHall)
    reverbUnit.wetDryMix = initial.reverb
    delayUnit.feedback = 0
    applyDelay(delayUnit, milliseconds: initial.delayMilliseconds)
    defer {
        monitorMixer.outputVolume = 0
        engine.stop()
        _ = recorder.stop(reason: "monitor_closed")
    }
    guard let inputUnit = inputNode.audioUnit, let outputUnit = outputNode.audioUnit else {
        throw ProbeFailure("AVAudioEngine did not expose configurable I/O AudioUnits")
    }
    try setDevice(inputUnit, ioDevice)
    if outputUnit != inputUnit { try setDevice(outputUnit, ioDevice) }
    let inputChannels = channelCount(input, scope: kAudioObjectPropertyScopeInput)
    let outputChannels = channelCount(output, scope: kAudioObjectPropertyScopeOutput)
    let sourceOutputChannels = min(UInt32(2), outputChannels)
    let layout = monitorChannelLayout(inputChannels: inputChannels,
                                     inputDeviceOutputChannels: inputDeviceOutputChannels,
                                     outputDeviceInputChannels: channelCount(output, scope: kAudioObjectPropertyScopeInput),
                                     outputChannels: outputChannels, sharedDevice: sharedDevice)
    guard channelCount(ioDevice, scope: kAudioObjectPropertyScopeOutput) == UInt32(layout.outputMap.count),
          channelCount(ioDevice, scope: kAudioObjectPropertyScopeInput) == layout.hardwareInputChannels else {
        throw ProbeFailure("The explicit route did not preserve the expected channel layout")
    }
    let inputMap = layout.inputMap
    let outputMap = layout.outputMap
    try setChannelMap(inputUnit, inputMap, scope: kAudioUnitScope_Output, bus: 1)
    try setChannelMap(outputUnit, outputMap, scope: kAudioUnitScope_Output, bus: 0)
    let outputRate = scalar(ioDevice, kAudioDevicePropertyNominalSampleRate, Float64(0)) ?? 0
    guard let inputFormat = AVAudioFormat(standardFormatWithSampleRate: inputNode.outputFormat(forBus: 0).sampleRate,
                                         channels: UInt32(inputMap.count)),
          let outputFormat = AVAudioFormat(standardFormatWithSampleRate: outputRate,
                                          channels: sourceOutputChannels),
          inputFormat.sampleRate > 0, outputFormat.sampleRate > 0 else {
        throw ProbeFailure("The explicit devices did not provide usable audio formats")
    }
    engine.attach(gainMixer)
    engine.attach(reverbUnit)
    engine.attach(delayUnit)
    engine.connect(inputNode, to: gainMixer, format: inputFormat)
    let effectFormat = try connectMonitorEffects(engine: engine, gainMixer: gainMixer, reverb: reverbUnit,
                                                delay: delayUnit, monitorMixer: monitorMixer, inputFormat: inputFormat)
    engine.connect(monitorMixer, to: outputNode, format: outputFormat)
    func verifySelectedRoute() throws {
        try verifyRoute(inputUnit, outputUnit, input: ioDevice, output: ioDevice)
        if !sharedDevice {
            guard try aggregateMembers(ioDevice) == [inputUID, outputUID] else {
                throw ProbeFailure("The engine did not retain both explicit devices")
            }
        }
        guard
              stringProperty(input, kAudioDevicePropertyDeviceUID) == inputUID,
              stringProperty(output, kAudioDevicePropertyDeviceUID) == outputUID,
              scalar(input, kAudioDevicePropertyDeviceIsAlive, UInt32(0)) == 1,
              scalar(output, kAudioDevicePropertyDeviceIsAlive, UInt32(0)) == 1 else {
            throw ProbeFailure("The engine did not retain both explicit devices")
        }
        try verifyChannelMap(inputUnit, inputMap, scope: kAudioUnitScope_Output, bus: 1)
        try verifyChannelMap(outputUnit, outputMap, scope: kAudioUnitScope_Output, bus: 0)
    }
    engine.prepare()
    try engine.start()
    try verifySelectedRoute()
    // Route-change notifications arrive on a CoreAudio thread; serialize them with stdin commands.
    let engineLock = NSLock()
    let observer = NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange, object: engine, queue: nil) { _ in
        engineLock.withLock {
            monitorMixer.outputVolume = 0
            engine.stop()
            let capture = recorder.stop(reason: "route_changed")
            try? emit(["event": "route_changed", "running": false, "muted": true, "capture": capture])
        }
    }
    defer { NotificationCenter.default.removeObserver(observer) }
    var muted = true
    var gain = initial.gain
    var monitorGain = initial.monitorGain
    var reverb = initial.reverb
    var delayMilliseconds = initial.delayMilliseconds
    var tapInstalled = false
    defer { if tapInstalled { delayUnit.removeTap(onBus: 0) } }
    let pitchStream = pitchDescriptor.map { PitchStream(descriptor: $0) }
    var pitchTapInstalled = false
    defer { if pitchTapInstalled { inputNode.removeTap(onBus: 0) } }
    try emit([
        "mode": "monitor", "event": "started", "status": "RUNNING_MUTED", "running": true, "muted": true,
        "input_device_id": input, "output_device_id": output, "gain": gain, "monitor_gain": monitorGain,
        "reverb": reverb, "delay_ms": delayMilliseconds,
        "input": deviceReport(input), "output": deviceReport(output),
        "engine_input_sample_rate_hz": inputFormat.sampleRate, "engine_output_sample_rate_hz": outputFormat.sampleRate,
        "input_presentation_latency_seconds": inputNode.presentationLatency,
        "output_presentation_latency_seconds": outputNode.presentationLatency,
        "gain_when_unmuted": gain, "system_defaults_changed": false, "private_route": true,
        "route_uses_private_aggregate": !sharedDevice,
        "acoustic_end_to_end_latency": "NOT_MEASURED", "tv_and_microphone_latency": "NOT_MEASURED",
        "capture": recorder.snapshot(),
        "commands": "mute | unmute | gain 0..1 | monitor_gain 0..1 | reverb 0..100 | delay 0..250 | record_start BASE64_PATH | record_stop | pitch_start | pitch_stop | status | quit",
        "timing_note": "Native monitoring uses the existing device buffer without changing system buffer settings. Additional delay cannot remove physical device latency. Driver/engine timing is not acoustic measurement.",
    ])
    while let line = readLine() {
        let parts = line.split(whereSeparator: { $0.isWhitespace })
        guard let command = parts.first else { continue }
        if command == "quit" { break }
        guard engine.isRunning else { throw ProbeFailure("Audio configuration changed; explicitly enable again after checking devices") }
        engineLock.withLock {
            do {
                try verifySelectedRoute()
                switch command {
                case "mute": muted = true
                case "unmute": muted = false
                case "gain":
                    guard parts.count == 2, let value = Float(parts[1]), value.isFinite, (0...1).contains(value) else {
                        throw ProbeFailure("Gain must be a finite number between 0 and 1")
                    }
                    gain = value
                    gainMixer.outputVolume = gain
                case "monitor_gain":
                    guard parts.count == 2, let value = Float(parts[1]), value.isFinite, (0...1).contains(value) else {
                        throw ProbeFailure("Monitor gain must be a finite number between 0 and 1")
                    }
                    monitorGain = value
                case "reverb":
                    guard parts.count == 2, let value = Float(parts[1]), value.isFinite, (0...100).contains(value) else {
                        throw ProbeFailure("Reverb must be a finite number between 0 and 100")
                    }
                    reverb = value
                    reverbUnit.wetDryMix = value
                case "delay":
                    guard parts.count == 2, let value = Double(parts[1]), value.isFinite, (0...250).contains(value) else {
                        throw ProbeFailure("Additional delay must be a finite number between 0 and 250 milliseconds")
                    }
                    delayMilliseconds = value
                    applyDelay(delayUnit, milliseconds: value)
                case "record_start":
                    guard parts.count == 2, let data = Data(base64Encoded: String(parts[1])),
                          let path = String(data: data, encoding: .utf8), path.hasPrefix("/") else {
                        throw ProbeFailure("Recording requires a private absolute destination")
                    }
                    try recorder.start(path: URL(fileURLWithPath: path), root: recordingRoot, format: effectFormat)
                    if !tapInstalled {
                        // Capture follows input gain/effects and precedes both
                        // independent monitor gain and mute on the main mixer.
                        delayUnit.installTap(onBus: 0, bufferSize: 1024, format: effectFormat) { buffer, time in recorder.append(buffer, at: time) }
                        tapInstalled = true
                    }
                case "record_stop":
                    _ = recorder.stop(reason: parts.count > 1 ? String(parts[1]) : nil)
                    if tapInstalled { delayUnit.removeTap(onBus: 0); tapInstalled = false }
                case "pitch_start":
                    guard let pitchStream else { throw ProbeFailure("Pitch streaming requires --pitch-fd") }
                    if !pitchTapInstalled {
                        // The dry input, before gain and effects, so reverb never smears the detected pitch.
                        inputNode.installTap(onBus: 0, bufferSize: 512, format: inputFormat) { buffer, time in pitchStream.append(buffer, at: time) }
                        pitchTapInstalled = true
                    }
                case "pitch_stop":
                    if pitchTapInstalled { inputNode.removeTap(onBus: 0); pitchTapInstalled = false }
                case "status": break
                default: throw ProbeFailure("Unknown monitor command")
                }
                monitorMixer.outputVolume = monitorOutputVolume(monitorGain, muted: muted)
                try emit(["event": "state", "command": String(command), "muted": muted, "gain": gain,
                          "monitor_gain": monitorGain, "monitor_output_volume": monitorMixer.outputVolume,
                          "reverb": reverb, "delay_ms": delayMilliseconds, "running": engine.isRunning, "capture": recorder.snapshot(),
                          "pitch_streaming": pitchTapInstalled])
            } catch {
                monitorMixer.outputVolume = 0
                muted = true
                let capture = recorder.stop(reason: "command_failed")
                try? emit(["event": "error", "command": String(command), "muted": true, "running": engine.isRunning, "capture": capture])
                FileHandle.standardError.write(Data("\(error)\n".utf8))
            }
        }
    }
}

@main
struct MicHelper {
    static func main() async {
        signal(SIGPIPE, SIG_IGN)  // a closed pitch pipe fails the write instead of ending the helper
        do {
            let args = Array(CommandLine.arguments.dropFirst())
            if args.contains("--help") {
                print("Usage: karoki-mic-helper [--list] [--json]\n       karoki-mic-helper --monitor --input DEVICE_ID --output DEVICE_ID [--recording-root DIRECTORY] [--gain 0..1] [--monitor-gain 0..1] [--reverb 0..100] [--delay 0..250]\nDefault: list devices only, no recording, no permission request, no device changes.\nMonitoring starts muted; stdin: mute, unmute, gain 0..1, monitor_gain 0..1, reverb 0..100, delay 0..250, record_start BASE64_PATH, record_stop, status, quit.")
                return
            }
            let allowed = Set(["--list", "--json", "--monitor", "--input", "--output", "--resolve-output", "--resolve-input",
                               "--recording-root", "--pitch-fd", "--gain", "--monitor-gain", "--reverb", "--delay"])
            let limits: [String: Double] = ["--gain": 1, "--monitor-gain": 1, "--reverb": 100, "--delay": 250]
            var input: AudioDeviceID?
            var output: AudioDeviceID?
            var resolveOutput: AudioDeviceID?
            var resolveInput: AudioDeviceID?
            var initial = MonitorSettings()
            var recordingRoot: URL?
            var pitchDescriptor: Int32?
            var index = 0
            while index < args.count {
                let argument = args[index]
                guard allowed.contains(argument) else { throw ProbeFailure("Unknown argument: \(argument)") }
                if argument == "--recording-root" {
                    index += 1
                    guard index < args.count, args[index].hasPrefix("/") else {
                        throw ProbeFailure("--recording-root requires an absolute internal directory")
                    }
                    recordingRoot = URL(fileURLWithPath: args[index]).standardizedFileURL
                } else if argument == "--pitch-fd" {
                    index += 1
                    guard index < args.count, let value = Int32(args[index]), value > 2, fcntl(value, F_GETFD) != -1 else {
                        throw ProbeFailure("--pitch-fd requires an open descriptor above 2")
                    }
                    pitchDescriptor = value
                } else if let maximum = limits[argument] {
                    index += 1
                    guard index < args.count, let value = Double(args[index]), value.isFinite, (0...maximum).contains(value) else {
                        throw ProbeFailure("\(argument) must be a finite number between 0 and \(maximum)")
                    }
                    switch argument {
                    case "--gain": initial.gain = Float(value)
                    case "--monitor-gain": initial.monitorGain = Float(value)
                    case "--reverb": initial.reverb = Float(value)
                    default: initial.delayMilliseconds = value
                    }
                } else if ["--input", "--output", "--resolve-output", "--resolve-input"].contains(argument) {
                    index += 1
                    guard index < args.count, let value = AudioDeviceID(args[index]), value > 0 else {
                        throw ProbeFailure("\(argument) requires a positive device ID from --list")
                    }
                    if argument == "--input" { input = value }
                    else if argument == "--output" { output = value }
                    else if argument == "--resolve-output" { resolveOutput = value }
                    else { resolveInput = value }
                }
                index += 1
            }
            if !args.contains("--monitor"), args.contains(where: { limits[$0] != nil }) {
                throw ProbeFailure("Initial monitor settings require --monitor")
            }
            if resolveOutput != nil || resolveInput != nil {
                let device = resolveOutput ?? resolveInput!
                let scope = resolveOutput != nil ? kAudioObjectPropertyScopeOutput : kAudioObjectPropertyScopeInput
                guard resolveOutput == nil || resolveInput == nil,
                      !args.contains("--monitor"), !args.contains("--list"), input == nil, output == nil,
                      try allDevices().contains(device), channelCount(device, scope: scope) > 0,
                      let uid = stringProperty(device, kAudioDevicePropertyDeviceUID), !uid.isEmpty else {
                    throw ProbeFailure("Select an available device for private route resolution")
                }
                // This internal invocation is captured by the local controller;
                // UIDs are never included in the ordinary inventory or UI.
                try emit(["device_id": device, "uid": uid])
            } else if args.contains("--monitor") {
                guard let input, let output else { throw ProbeFailure("--monitor requires both --input and --output; no default route is chosen") }
                guard !args.contains("--list") else { throw ProbeFailure("--list and --monitor cannot be combined") }
                let defaultRoot = URL(fileURLWithPath: CommandLine.arguments[0]).standardizedFileURL
                    .deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("recordings")
                try await monitor(input: input, output: output, recordingRoot: recordingRoot ?? defaultRoot,
                                  pitchDescriptor: pitchDescriptor, initial: initial)
            } else {
                guard input == nil, output == nil else { throw ProbeFailure("Device selection requires explicit --monitor; no audio was started") }
                let devices = try allDevices().map(deviceReport)
                let hasUSBInput = devices.contains { device in
                    device["transport"] as? String == "USB" && ((device["input"] as? [String: Any])?["channels"] as? UInt32 ?? 0) > 0
                }
                let hasDisplayOutput = devices.contains { device in
                    ["HDMI", "DisplayPort"].contains(device["transport"] as? String ?? "") && ((device["output"] as? [String: Any])?["channels"] as? UInt32 ?? 0) > 0
                }
                let hasMonitorOutput = devices.contains { device in
                    supportsMonitorOutput(device["transport"] as? String ?? "",
                                          channels: (device["output"] as? [String: Any])?["channels"] as? UInt32 ?? 0)
                }
                let hasMonitorInput = devices.contains { device in
                    supportsMonitorInput(device["transport"] as? String ?? "",
                                         channels: (device["input"] as? [String: Any])?["channels"] as? UInt32 ?? 0)
                }
                let defaultOutput = scalar(AudioObjectID(kAudioObjectSystemObject),
                                           kAudioHardwarePropertyDefaultOutputDevice, AudioDeviceID(0))
                try emit(["mode": "list_only", "status": "PASS", "microphone_authorization": authorizationName(),
                          "audio_started": false, "system_defaults_changed": false, "devices": devices,
                          "default_output_device_id": defaultOutput as Any? ?? NSNull(),
                          "usb_microphone_present": hasUSBInput, "hdmi_or_displayport_output_present": hasDisplayOutput,
                          "monitor_output_present": hasMonitorOutput,
                          "monitor_input_present": hasMonitorInput,
                          "intended_route_status": hasMonitorInput && hasMonitorOutput ? "NOT_TESTED" : "BLOCKED",
                          "acoustic_end_to_end_latency": "NOT_MEASURED",
                          "timing_note": "These are driver-reported properties, not measured singing latency. No audio samples were read."])
            }
        } catch {
            FileHandle.standardError.write(Data("BLOCKED: \(error)\n".utf8))
            exit(1)
        }
    }
}
