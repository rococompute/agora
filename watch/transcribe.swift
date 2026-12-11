import AVFoundation
import Foundation
import Speech

// transcribe AUDIO_FILE prints the on-device transcript of a recording.
// voice.cjs compiles it on first use. SpeechTranscriber runs locally and needs
// no speech-recognition permission; its language assets download once.
@main
struct Transcribe {
    static func main() async {
        guard CommandLine.arguments.count == 2 else {
            FileHandle.standardError.write("usage: transcribe AUDIO_FILE\n".data(using: .utf8)!)
            exit(2)
        }
        do {
            print(try await transcribe(URL(fileURLWithPath: CommandLine.arguments[1])))
        } catch {
            FileHandle.standardError.write("transcribe: \(error)\n".data(using: .utf8)!)
            exit(1)
        }
    }

    static func transcribe(_ url: URL) async throws -> String {
        var found = await SpeechTranscriber.supportedLocale(equivalentTo: Locale.current)
        if found == nil {
            found = await SpeechTranscriber.supportedLocale(equivalentTo: Locale(identifier: "en-US"))
        }
        guard SpeechTranscriber.isAvailable, let locale = found else { throw NSError(domain: "transcribe", code: 1, userInfo: [NSLocalizedDescriptionKey: "on-device speech recognition is unavailable"]) }
        let transcriber = SpeechTranscriber(locale: locale, preset: .transcription)
        if let request = try await AssetInventory.assetInstallationRequest(supporting: [transcriber]) {
            try await request.downloadAndInstall()
        }
        let file = try AVAudioFile(forReading: url)
        let collect = Task {
            var text = ""
            for try await result in transcriber.results where result.isFinal {
                text += String(result.text.characters)
            }
            return text
        }
        let analyzer = SpeechAnalyzer(modules: [transcriber])
        if let end = try await analyzer.analyzeSequence(from: file) {
            try await analyzer.finalizeAndFinish(through: end)
        } else {
            await analyzer.cancelAndFinishNow()
        }
        return try await collect.value.trimmingCharacters(in: .whitespacesAndNewlines)
    }
}
