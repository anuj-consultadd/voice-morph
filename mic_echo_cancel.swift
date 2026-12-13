// Captures a microphone and writes mono 32-bit float samples to standard output.
//
//   mic_echo_cancel <sample rate> <cancel|plain> [microphone name] [speaker name]
//
// With "cancel" it uses macOS's own voice processing, the echo canceller that call apps use:
// whatever the named speaker is playing (the other people in a meeting) is removed from the
// microphone signal, so only the person at the Mac is left. With "plain" the microphone is
// passed through untouched. Empty names mean the system default devices.
//
// Build:  swiftc -O -swift-version 5 mic_echo_cancel.swift -o mic_echo_cancel
// live_voice.py builds it by itself when speaker mode is first used.
import AudioToolbox
import AVFoundation
import CoreAudio
import Foundation

func note(_ message: String) {
    FileHandle.standardError.write((message + "\n").data(using: .utf8)!)
}

func fail(_ message: String) -> Never {
    note("ERROR " + message)
    exit(1)
}

func check(_ status: OSStatus, _ what: String) {
    if status != noErr { fail("\(what) (code \(status))") }
}

// ---------- finding devices by name ----------

func address(_ selector: AudioObjectPropertySelector,
             _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal) -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress(mSelector: selector, mScope: scope, mElement: kAudioObjectPropertyElementMain)
}

func deviceName(_ id: AudioDeviceID) -> String {
    var where_ = address(kAudioObjectPropertyName)
    var value: Unmanaged<CFString>?
    var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
    guard AudioObjectGetPropertyData(id, &where_, 0, nil, &size, &value) == noErr, let name = value else { return "" }
    return name.takeRetainedValue() as String
}

func hasStreams(_ id: AudioDeviceID, input: Bool) -> Bool {
    var where_ = address(kAudioDevicePropertyStreams, input ? kAudioDevicePropertyScopeInput : kAudioDevicePropertyScopeOutput)
    var size: UInt32 = 0
    return AudioObjectGetPropertyDataSize(id, &where_, 0, nil, &size) == noErr && size > 0
}

func sampleRate(_ id: AudioDeviceID) -> Double {
    var where_ = address(kAudioDevicePropertyNominalSampleRate)
    var value = Float64(0)
    var size = UInt32(MemoryLayout<Float64>.size)
    AudioObjectGetPropertyData(id, &where_, 0, nil, &size, &value)
    return value
}

func defaultDevice(input: Bool) -> AudioDeviceID {
    var where_ = address(input ? kAudioHardwarePropertyDefaultInputDevice : kAudioHardwarePropertyDefaultOutputDevice)
    var id = AudioDeviceID(0)
    var size = UInt32(MemoryLayout<AudioDeviceID>.size)
    AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &where_, 0, nil, &size, &id)
    return id
}

func device(named wanted: String, input: Bool) -> AudioDeviceID {
    if wanted.isEmpty { return defaultDevice(input: input) }
    var where_ = address(kAudioHardwarePropertyDevices)
    var size: UInt32 = 0
    AudioObjectGetPropertyDataSize(AudioObjectID(kAudioObjectSystemObject), &where_, 0, nil, &size)
    var ids = [AudioDeviceID](repeating: 0, count: Int(size) / MemoryLayout<AudioDeviceID>.size)
    AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &where_, 0, nil, &size, &ids)
    for id in ids where deviceName(id) == wanted && hasStreams(id, input: input) {
        return id
    }
    fail("no \(input ? "microphone" : "speaker") called \"\(wanted)\"")
}

// ---------- settings ----------

let arguments = CommandLine.arguments
guard arguments.count >= 3, let rate = Double(arguments[1]), rate >= 8000 else {
    fail("usage: mic_echo_cancel <sample rate> <cancel|plain> [microphone name] [speaker name]")
}
let cancel = arguments[2] == "cancel"
var microphone = device(named: arguments.count > 3 ? arguments[3] : "", input: true)
var speaker = device(named: arguments.count > 4 ? arguments[4] : "", input: false)
let deviceRate = sampleRate(microphone)
guard deviceRate > 0 else { fail("the microphone \"\(deviceName(microphone))\" reports no sample rate") }

// ---------- converting to the wanted sample rate and writing ----------

enum Shared {
    static var unit: AudioUnit?
    static var mono: AVAudioFormat!
    static var target: AVAudioFormat!
    static var converter: AVAudioConverter!
    static var ratio = 1.0
    static let writer = DispatchQueue(label: "writer")
    static let output = FileHandle.standardOutput
}
Shared.mono = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: deviceRate, channels: 1, interleaved: false)!
Shared.target = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: rate, channels: 1, interleaved: false)!
Shared.ratio = rate / deviceRate
guard let made = AVAudioConverter(from: Shared.mono, to: Shared.target) else { fail("cannot convert to \(Int(rate)) Hz") }
Shared.converter = made
signal(SIGPIPE, SIG_IGN)

func convertAndWrite(_ bytes: Data, _ frames: UInt32) {
    guard let chunk = AVAudioPCMBuffer(pcmFormat: Shared.mono, frameCapacity: frames) else { return }
    chunk.frameLength = frames
    bytes.withUnsafeBytes { raw in
        _ = memcpy(chunk.floatChannelData![0], raw.baseAddress!, bytes.count)
    }
    let capacity = AVAudioFrameCount(Double(frames) * Shared.ratio) + 64
    guard let converted = AVAudioPCMBuffer(pcmFormat: Shared.target, frameCapacity: capacity) else { return }
    var fed = false
    var problem: NSError?
    Shared.converter.convert(to: converted, error: &problem) { _, state in
        if fed {
            state.pointee = .noDataNow
            return nil
        }
        fed = true
        state.pointee = .haveData
        return chunk
    }
    guard converted.frameLength > 0 else { return }
    let out = Data(bytes: converted.floatChannelData![0], count: Int(converted.frameLength) * MemoryLayout<Float>.size)
    do { try Shared.output.write(contentsOf: out) } catch { exit(0) }   // the reader has gone away
}

// ---------- the audio unit ----------

var description = AudioComponentDescription(
    componentType: kAudioUnitType_Output,
    componentSubType: cancel ? kAudioUnitSubType_VoiceProcessingIO : kAudioUnitSubType_HALOutput,
    componentManufacturer: kAudioUnitManufacturer_Apple, componentFlags: 0, componentFlagsMask: 0)
guard let component = AudioComponentFindNext(nil, &description) else { fail("the system audio unit is missing") }
var created: AudioUnit?
check(AudioComponentInstanceNew(component, &created), "could not create the audio unit")
let unit = created!
Shared.unit = unit

var on: UInt32 = 1
var off: UInt32 = 0
let flagSize = UInt32(MemoryLayout<UInt32>.size)
let idSize = UInt32(MemoryLayout<AudioDeviceID>.size)
// Element 1 is the microphone side, element 0 the speaker side.
check(AudioUnitSetProperty(unit, kAudioOutputUnitProperty_EnableIO, kAudioUnitScope_Input, 1, &on, flagSize), "could not enable the microphone")
if cancel {
    check(AudioUnitSetProperty(unit, kAudioOutputUnitProperty_CurrentDevice, kAudioUnitScope_Global, 1, &microphone, idSize),
          "could not use the microphone \"\(deviceName(microphone))\"")
    check(AudioUnitSetProperty(unit, kAudioOutputUnitProperty_CurrentDevice, kAudioUnitScope_Global, 0, &speaker, idSize),
          "could not use the speaker \"\(deviceName(speaker))\"")
    if #available(macOS 14.0, *) {
        // Do not turn other apps (the meeting) down while this runs.
        var ducking = AUVoiceIOOtherAudioDuckingConfiguration(mEnableAdvancedDucking: false, mDuckingLevel: .min)
        AudioUnitSetProperty(unit, kAUVoiceIOProperty_OtherAudioDuckingConfiguration, kAudioUnitScope_Global, 0, &ducking,
                             UInt32(MemoryLayout<AUVoiceIOOtherAudioDuckingConfiguration>.size))
    }
} else {
    check(AudioUnitSetProperty(unit, kAudioOutputUnitProperty_EnableIO, kAudioUnitScope_Output, 0, &off, flagSize), "could not switch the speaker side off")
    check(AudioUnitSetProperty(unit, kAudioOutputUnitProperty_CurrentDevice, kAudioUnitScope_Global, 0, &microphone, idSize),
          "could not use the microphone \"\(deviceName(microphone))\"")
}

var wanted = AudioStreamBasicDescription(
    mSampleRate: deviceRate, mFormatID: kAudioFormatLinearPCM,
    mFormatFlags: kAudioFormatFlagIsFloat | kAudioFormatFlagIsPacked | kAudioFormatFlagIsNonInterleaved,
    mBytesPerPacket: 4, mFramesPerPacket: 1, mBytesPerFrame: 4, mChannelsPerFrame: 1, mBitsPerChannel: 32, mReserved: 0)
let formatSize = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
check(AudioUnitSetProperty(unit, kAudioUnitProperty_StreamFormat, kAudioUnitScope_Output, 1, &wanted, formatSize), "the microphone format was refused")
if cancel {
    check(AudioUnitSetProperty(unit, kAudioUnitProperty_StreamFormat, kAudioUnitScope_Input, 0, &wanted, formatSize), "the speaker format was refused")
}

// Called by the sound system every few milliseconds when fresh microphone samples are ready.
func onMicrophone(_ context: UnsafeMutableRawPointer, _ flags: UnsafeMutablePointer<AudioUnitRenderActionFlags>,
                  _ timestamp: UnsafePointer<AudioTimeStamp>, _ bus: UInt32, _ frames: UInt32,
                  _ data: UnsafeMutablePointer<AudioBufferList>?) -> OSStatus {
    guard let unit = Shared.unit else { return noErr }
    var list = AudioBufferList(mNumberBuffers: 1,
                               mBuffers: AudioBuffer(mNumberChannels: 1, mDataByteSize: frames * 4, mData: nil))
    let status = AudioUnitRender(unit, flags, timestamp, 1, frames, &list)
    guard status == noErr, let samples = list.mBuffers.mData else { return status }
    let bytes = Data(bytes: samples, count: Int(frames) * MemoryLayout<Float>.size)
    Shared.writer.async { convertAndWrite(bytes, frames) }
    return noErr
}
var microphoneCallback = AURenderCallbackStruct(inputProc: onMicrophone, inputProcRefCon: nil)
check(AudioUnitSetProperty(unit, kAudioOutputUnitProperty_SetInputCallback, kAudioUnitScope_Global, 0, &microphoneCallback,
                           UInt32(MemoryLayout<AURenderCallbackStruct>.size)), "could not listen to the microphone")

// This program plays nothing itself: its speaker side stays silent. It exists so that the unit
// knows which speaker to cancel.
func playSilence(_ context: UnsafeMutableRawPointer, _ flags: UnsafeMutablePointer<AudioUnitRenderActionFlags>,
                 _ timestamp: UnsafePointer<AudioTimeStamp>, _ bus: UInt32, _ frames: UInt32,
                 _ data: UnsafeMutablePointer<AudioBufferList>?) -> OSStatus {
    guard let data = data else { return noErr }
    for buffer in UnsafeMutableAudioBufferListPointer(data) {
        if let samples = buffer.mData { memset(samples, 0, Int(buffer.mDataByteSize)) }
    }
    flags.pointee.insert(.unitRenderAction_OutputIsSilence)
    return noErr
}
if cancel {
    var speakerCallback = AURenderCallbackStruct(inputProc: playSilence, inputProcRefCon: nil)
    check(AudioUnitSetProperty(unit, kAudioUnitProperty_SetRenderCallback, kAudioUnitScope_Input, 0, &speakerCallback,
                               UInt32(MemoryLayout<AURenderCallbackStruct>.size)), "could not set up the speaker side")
}

check(AudioUnitInitialize(unit), "the microphone could not be opened")
check(AudioOutputUnitStart(unit), "the microphone could not be started")
note("READY \(cancel ? "cancel" : "plain") | microphone: \(deviceName(microphone)) | speaker: \(deviceName(speaker)) | "
     + "\(Int(deviceRate)) Hz -> \(Int(rate)) Hz mono")
dispatchMain()
