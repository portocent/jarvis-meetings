// jarvis-audio-helper — macOS system audio routing for Jarvis.
//
// Compiles on demand with `swiftc` (Xcode Command Line Tools only; no Xcode
// required). Machine-readable output on stdout, human errors on stderr.
//
// Subcommands:
//   list                                → "<kind>\t<uid>\t<name>\t<default|->"
//   get-default                         → "<uid>\t<name>"
//   set-default <uid>                   → "ok"
//   create-multioutput --uid U --name N --add UID [--add UID]...  → "<uid>\t<name>"
//   destroy-multioutput <uid>           → "ok"
//
// create-multioutput builds a **Multi-Output Device** (mirrored, not
// channel-stacked) via AudioHardwareCreateAggregateDevice +
// kAudioAggregateDeviceIsStackedKey=1 — the same thing Audio MIDI Setup
// creates by hand. Idempotent: if the UID already exists it is returned
// as-is. The FIRST --add is the master (drift compensation off); every
// additional subdevice gets drift compensation enabled.

import Foundation
import CoreAudio

func fail(_ msg: String) -> Never {
    FileHandle.standardError.write(Data("error: \(msg)\n".utf8))
    exit(1)
}

func propAddr(_ sel: AudioObjectPropertySelector,
              _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal)
    -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress(mSelector: sel, mScope: scope,
                               mElement: kAudioObjectPropertyElementMaster)
}

func systemObject() -> AudioObjectID { AudioObjectID(kAudioObjectSystemObject) }

func getStringProperty(_ id: AudioObjectID,
                       _ selector: AudioObjectPropertySelector,
                       _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal)
    -> String? {
    var value: Unmanaged<CFString>?
    var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
    var addr = propAddr(selector, scope)
    guard AudioObjectGetPropertyData(id, &addr, 0, nil, &size, &value) == noErr,
          let cf = value else { return nil }
    return cf.takeRetainedValue() as String
}

func hasStreams(_ id: AudioObjectID, _ scope: AudioObjectPropertyScope) -> Bool {
    var addr = propAddr(kAudioDevicePropertyStreams, scope)
    var size: UInt32 = 0
    return AudioObjectGetPropertyDataSize(id, &addr, 0, nil, &size) == noErr && size > 0
}

func allDeviceIDs() -> [AudioDeviceID] {
    var addr = propAddr(kAudioHardwarePropertyDevices)
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(systemObject(), &addr, 0, nil, &size) == noErr,
          size > 0 else { return [] }
    var ids = [AudioDeviceID](repeating: 0,
                              count: Int(size) / MemoryLayout<AudioDeviceID>.size)
    guard AudioObjectGetPropertyData(systemObject(), &addr, 0, nil, &size, &ids) == noErr
    else { return [] }
    return ids
}

struct Device {
    let id: AudioDeviceID
    let uid: String
    let name: String
    let hasOutput: Bool
    let hasInput: Bool
    let isAggregate: Bool
}

func transportType(_ id: AudioDeviceID) -> UInt32 {
    var ttype = UInt32(0)
    var size = UInt32(MemoryLayout<UInt32>.size)
    var addr = propAddr(kAudioDevicePropertyTransportType)
    guard AudioObjectGetPropertyData(id, &addr, 0, nil, &size, &ttype) == noErr
    else { return 0 }
    return ttype
}

func deviceInfo(_ id: AudioDeviceID) -> Device? {
    guard let uid = getStringProperty(id, kAudioDevicePropertyDeviceUID),
          let name = getStringProperty(id, kAudioObjectPropertyName) else { return nil }
    return Device(
        id: id, uid: uid, name: name,
        hasOutput: hasStreams(id, kAudioObjectPropertyScopeOutput),
        hasInput: hasStreams(id, kAudioObjectPropertyScopeInput),
        isAggregate: transportType(id) == kAudioDeviceTransportTypeAggregate
    )
}

func allDevices() -> [Device] {
    allDeviceIDs().compactMap { deviceInfo($0) }
}

func defaultOutputDevice() -> Device? {
    var addr = propAddr(kAudioHardwarePropertyDefaultOutputDevice)
    var id = AudioDeviceID(0)
    var size = UInt32(MemoryLayout<AudioDeviceID>.size)
    guard AudioObjectGetPropertyData(systemObject(), &addr, 0, nil, &size, &id) == noErr,
          id != 0 else { return nil }
    return deviceInfo(id)
}

func setDefaultOutput(_ uid: String) {
    guard let dev = deviceByUID(uid) else { fail("no device with UID '\(uid)'") }
    var devID = dev.id
    var size = UInt32(MemoryLayout<AudioDeviceID>.size)
    var addr = propAddr(kAudioHardwarePropertyDefaultOutputDevice)
    let status = AudioObjectSetPropertyData(systemObject(), &addr, 0, nil, size, &devID)
    guard status == noErr else { fail("set-default failed: OSStatus \(status)") }
    print("ok")
}

func deviceByUID(_ uid: String) -> Device? {
    var qualifier = uid as CFString
    var addr = propAddr(kAudioHardwarePropertyTranslateUIDToDevice)
    var id = AudioDeviceID(0)
    var size = UInt32(MemoryLayout<AudioDeviceID>.size)
    let status = AudioObjectGetPropertyData(
        systemObject(), &addr,
        UInt32(MemoryLayout<CFString>.size), &qualifier,
        &size, &id)
    guard status == noErr, id != 0 else { return nil }
    return deviceInfo(id)
}

func createMultiOutput(uid: String, name: String, subUIDs: [String]) {
    guard !subUIDs.isEmpty else { fail("create-multioutput needs at least one --add") }
    // Idempotent: same UID → return the existing device untouched.
    if let existing = deviceByUID(uid) {
        print("\(existing.uid)\t\(existing.name)")
        return
    }
    let subList: [[String: Any]] = subUIDs.enumerated().map { index, subUID in
        [kAudioSubDeviceUIDKey: subUID,
         kAudioSubDeviceDriftCompensationKey: NSNumber(value: index == 0 ? 0 : 1)]
    }
    let description: [String: Any] = [
        kAudioAggregateDeviceNameKey: name,
        kAudioAggregateDeviceUIDKey: uid,
        kAudioAggregateDeviceSubDeviceListKey: subList,
        kAudioAggregateDeviceMasterSubDeviceKey: subUIDs[0],
        kAudioAggregateDeviceIsStackedKey: NSNumber(value: 1),
    ]
    var deviceID = AudioDeviceID(0)
    let status = AudioHardwareCreateAggregateDevice(description as CFDictionary, &deviceID)
    guard status == noErr else {
        fail("AudioHardwareCreateAggregateDevice failed: OSStatus \(status)")
    }
    print("\(uid)\t\(name)")
}

func destroyMultiOutput(_ uid: String) {
    guard let dev = deviceByUID(uid) else {
        print("ok")  // already gone → idempotent
        return
    }
    let status = AudioHardwareDestroyAggregateDevice(dev.id)
    guard status == noErr else { fail("destroy failed: OSStatus \(status)") }
    print("ok")
}

// MARK: - CLI

let args = Array(CommandLine.arguments.dropFirst())
guard let cmd = args.first else {
    fail("usage: jarvis-audio-helper <list|get-default|set-default|create-multioutput|destroy-multioutput> ...")
}

switch cmd {
case "list":
    let def = defaultOutputDevice()
    let devices = allDevices().sorted { a, b in
        (a.hasOutput, b.hasOutput) == (true, false) ? true :
        (a.hasOutput, b.hasOutput) == (false, true) ? false : a.name < b.name
    }
    for d in devices where d.hasOutput || d.hasInput {
        let kind = d.hasOutput && d.hasInput ? "inout" : (d.hasOutput ? "output" : "input")
        let isDefault = (d.uid == def?.uid) ? "default" : "-"
        let agg = d.isAggregate ? "aggregate" : "physical"
        print("\(kind)\t\(d.uid)\t\(d.name)\t\(isDefault)\t\(agg)")
    }

case "get-default":
    guard let d = defaultOutputDevice() else { fail("no default output device") }
    print("\(d.uid)\t\(d.name)")

case "set-default":
    guard args.count == 2 else { fail("usage: set-default <uid>") }
    setDefaultOutput(args[1])

case "create-multioutput":
    var uid: String?
    var name: String?
    var adds: [String] = []
    var i = 1
    while i < args.count {
        switch args[i] {
        case "--uid": i += 1; guard i < args.count else { fail("--uid needs a value") }; uid = args[i]
        case "--name": i += 1; guard i < args.count else { fail("--name needs a value") }; name = args[i]
        case "--add": i += 1; guard i < args.count else { fail("--add needs a value") }; adds.append(args[i])
        default: fail("unknown argument '\(args[i])'")
        }
        i += 1
    }
    guard let u = uid, let n = name, !adds.isEmpty else {
        fail("usage: create-multioutput --uid U --name N --add UID [--add UID]...")
    }
    createMultiOutput(uid: u, name: n, subUIDs: adds)

case "destroy-multioutput":
    guard args.count == 2 else { fail("usage: destroy-multioutput <uid>") }
    destroyMultiOutput(args[1])

default:
    fail("unknown command '\(cmd)'")
}
