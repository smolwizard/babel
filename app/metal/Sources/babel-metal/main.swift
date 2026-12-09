// babel-metal: keeps Cohere Transcribe 2 Nano loaded on the GPU (cohere-metal) and transcribes for Babel.
//
// Babel starts it once and talks to it over stdin/stdout, one request at a time (MetalHelper in babel.py):
//   start      babel-metal MODEL_DIR
//              -> {"ready":true,"load_s":0.4,"gpu":"Apple M3 Pro","profile":"apple9-compact"}
//              or {"error":"…","code":"macos"|"load"} and exit (Babel then uses its PyTorch engine)
//   transcribe a JSON line, then n little-endian float32 samples (16 kHz mono, in [-1, 1)):
//              {"op":"transcribe","n":48000,"mode":"clean","language":"auto"}
//              -> {"text":"…","ms":15.2} or {"error":"…"}
//   warm       {"op":"warm"} -> {"ok":true}   (keeps the GPU clocks up while someone is talking)
//   quit       {"op":"quit"}, or close stdin
// A request it can't read ends it: after a bad header the samples that follow can't be found any more.
import CohereMetal
import Foundation
import Metal

func send(_ object: [String: Any]) {
    var data = (try? JSONSerialization.data(withJSONObject: object)) ?? Data(#"{"error":"reply not encodable"}"#.utf8)
    data.append(0x0A)
    data.withUnsafeBytes { (raw: UnsafeRawBufferPointer) in
        guard let base = raw.baseAddress else { return }
        var offset = 0
        while offset < raw.count {
            let n = write(1, base + offset, raw.count - offset)
            if n < 0 && errno == EINTR { continue }
            if n <= 0 { exit(1) }  // Babel has gone
            offset += n
        }
    }
}

/// One line from stdin without its newline, or nil at the end (or if it is absurdly long).
func readRequestLine() -> String? {
    var bytes: [UInt8] = []
    var byte: UInt8 = 0
    while true {
        let n = read(0, &byte, 1)
        if n < 0 && errno == EINTR { continue }
        if n <= 0 { return nil }
        if byte == 0x0A { return String(decoding: bytes, as: UTF8.self) }
        bytes.append(byte)
        if bytes.count > 65536 { return nil }
    }
}

/// Exactly `count` float32 samples from stdin, or nil if it ends first.
func readSamples(_ count: Int) -> [Float]? {
    if count == 0 { return [] }
    var samples = [Float](repeating: 0, count: count)
    let total = count * MemoryLayout<Float>.size
    let complete = samples.withUnsafeMutableBytes { (raw: UnsafeMutableRawBufferPointer) -> Bool in
        guard let base = raw.baseAddress else { return false }
        var offset = 0
        while offset < total {
            let n = read(0, base + offset, total - offset)
            if n < 0 && errno == EINTR { continue }
            if n <= 0 { return false }
            offset += n
        }
        return true
    }
    return complete ? samples : nil  // Apple silicon is little-endian, like the bytes Babel sends
}

signal(SIGPIPE, SIG_IGN)
let arguments = CommandLine.arguments
guard arguments.count == 2 else {
    send(["error": "usage: babel-metal MODEL_DIR", "code": "usage"])
    exit(2)
}

let started = Date()
let engine: Engine
do {
    engine = try Engine(folder: URL(fileURLWithPath: arguments[1], isDirectory: true))
    try engine.keepWarm()  // the first run compiles the kernels for this GPU; do it before saying ready
} catch EngineError.needsMacOS26 {
    send(["error": EngineError.needsMacOS26.localizedDescription, "code": "macos"])
    exit(3)
} catch {
    send(["error": error.localizedDescription, "code": "load"])
    exit(1)
}
send(["ready": true, "load_s": Date().timeIntervalSince(started), "gpu": engine.device.name,
      "profile": engine.gpuProfile.rawValue])

let maxSamples = 16000 * 60 * 60 * 6  // six hours: anything longer is a broken request
while let line = readRequestLine() {
    guard let header = (try? JSONSerialization.jsonObject(with: Data(line.utf8))) as? [String: Any],
          let op = header["op"] as? String else {
        send(["error": "unreadable request"])
        exit(1)
    }
    switch op {
    case "transcribe":
        guard let count = header["n"] as? Int, count >= 0, count <= maxSamples else {
            send(["error": "bad sample count"])
            exit(1)
        }
        guard let samples = readSamples(count) else { exit(1) }
        let mode = Engine.Mode(rawValue: header["mode"] as? String ?? "clean") ?? .clean
        let language = header["language"] as? String ?? "auto"
        let t0 = Date()
        do {
            let (text, _) = try engine.transcribe(samples, mode: mode, language: language)
            send(["text": text, "ms": Date().timeIntervalSince(t0) * 1000])
        } catch {
            send(["error": error.localizedDescription])
        }
    case "warm":
        do {
            try engine.keepWarm()
            send(["ok": true])
        } catch {
            send(["error": error.localizedDescription])
        }
    case "quit":
        exit(0)
    default:
        send(["error": "unknown request \(op)"])
    }
}
exit(0)
