import AVFoundation
import SwiftUI

extension ReadAloudVoice {
    /// The installed voices as last read, for a view that is opening: asking
    /// macOS for its voices took a noticeable share of Settings › General › Voice's first
    /// frame. The first call reads them; later calls return what was read and
    /// read again half a second later, once the panel has drawn and settled.
    @MainActor static func installedForOpening(_ update: @escaping @MainActor ([Candidate]) -> Void) -> [Candidate] {
        if let kept = keptVoices {
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) {
                let fresh = installed()
                keptVoices = fresh
                if fresh != kept { update(fresh) }
            }
            return kept
        }
        let fresh = installed()
        keptVoices = fresh
        return fresh
    }
    @MainActor private static var keptVoices: [Candidate]?

    /// What installedForOpening would return without asking macOS: the voices
    /// as last read, or none before the first read. A view seeds its list with
    /// it in init, so the Voice row's first frame already names the voice.
    @MainActor static var keptForOpening: [Candidate] { keptVoices ?? [] }

    /// Reads the voices off the main thread when nothing has read them yet, so
    /// even the first Settings › General draws the Voice row from a kept list.
    @MainActor static func warmForOpening() {
        guard keptVoices == nil else { return }
        Task.detached(priority: .utility) {
            let fresh = installed()
            await MainActor.run { if keptVoices == nil { keptVoices = fresh } }
        }
    }

    /// The Mac's installed speech voices, as Candidates.
    static func installed() -> [Candidate] {
        AVSpeechSynthesisVoice.speechVoices().map { voice in
            let quality: Int
            switch voice.quality {
            case .premium: quality = 2
            case .enhanced: quality = 1
            default: quality = 0
            }
            let gender: Gender
            switch voice.gender {
            case .male: gender = .male
            case .female: gender = .female
            default: gender = .unspecified
            }
            return Candidate(id: voice.identifier, name: voice.name, language: voice.language,
                             quality: quality, gender: gender)
        }
    }

    static var savedChoice: String? { UserDefaults.standard.string(forKey: defaultsKey) }
    static var savedRateMultiple: Double {
        rateMultiple(UserDefaults.standard.object(forKey: rateKey) as? Double)
    }

    /// Sets the chosen voice and rate on an utterance. A saved voice that was
    /// removed falls back to the automatic one, then the system voice.
    static func apply(to utterance: AVSpeechUtterance, choice: String? = savedChoice,
                      rateMultiple: Double = savedRateMultiple) {
        if case .voice(let id) = resolve(saved: choice, among: installed(),
                                          language: language(of: utterance.speechString)),
           let voice = AVSpeechSynthesisVoice(identifier: id) {
            utterance.voice = voice
        }
        // Unchanged at 1, as before the picker.
        guard abs(rateMultiple - 1) > 0.001 else { return }
        let rate = Double(AVSpeechUtteranceDefaultSpeechRate) * rateMultiple
        utterance.rate = Float(min(max(rate, Double(AVSpeechUtteranceMinimumSpeechRate)),
                                   Double(AVSpeechUtteranceMaximumSpeechRate)))
    }
}

/// Speaks a short sample with the voice and rate on screen.
@MainActor
final class ReadAloudPreview: NSObject, ObservableObject, AVSpeechSynthesizerDelegate {
    @Published private(set) var speaking = false
    private let synthesizer = AVSpeechSynthesizer()

    override init() {
        super.init()
        synthesizer.delegate = self
    }

    func play(choice: String, rate: Double) {
        stop()
        let utterance = AVSpeechUtterance(string: "Hi, I'm Harbor. This is how I'll read your answers.")
        ReadAloudVoice.apply(to: utterance, choice: choice.isEmpty ? nil : choice,
                             rateMultiple: ReadAloudVoice.rateMultiple(rate))
        speaking = true
        synthesizer.speak(utterance)
    }

    func stop() {
        guard synthesizer.isSpeaking || speaking else { return }
        synthesizer.stopSpeaking(at: .immediate)
        speaking = false
    }

    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
        Task { @MainActor in if !self.synthesizer.isSpeaking { self.speaking = false } }
    }

    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didCancel utterance: AVSpeechUtterance) {
        Task { @MainActor in if !self.synthesizer.isSpeaking { self.speaking = false } }
    }
}
