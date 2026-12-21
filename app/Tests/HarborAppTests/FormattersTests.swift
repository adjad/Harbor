import Foundation
import XCTest
@testable import HarborApp

/// Pure text formatters: clock times, durations, sizes, model names, titles.
final class FormattersTests: XCTestCase {
    func testUserHoursClockTwelveAndTwentyFourHour() {
        XCTAssertEqual(UserHours.clock(0), "Midnight")
        XCTAssertEqual(UserHours.clock(720), "Noon")
        XCTAssertEqual(UserHours.clock(540), "9 AM")
        XCTAssertEqual(UserHours.clock(30), "12:30 AM")
        XCTAssertEqual(UserHours.clock(750), "12:30 PM")
        XCTAssertEqual(UserHours.clock(1050), "5:30 PM")
        // Out-of-range minutes wrap onto the clock instead of producing nonsense.
        XCTAssertEqual(UserHours.clock(-60), "11 PM")
        XCTAssertEqual(UserHours.clock(1440), "Midnight")
        XCTAssertEqual(UserHours.clock(540, h24: true), "09:00")
        XCTAssertEqual(UserHours.clock(0, h24: true), "00:00")
        XCTAssertEqual(UserHours.clock(1050, h24: true), "17:30")
    }

    func testUserHoursClockList() {
        XCTAssertEqual(UserHours.clockList([]), "")
        XCTAssertEqual(UserHours.clockList([540]), "9 AM")
        XCTAssertEqual(UserHours.clockList([540, 780, 1020]), "9 AM, 1 PM and 5 PM")
        XCTAssertEqual(UserHours.clockList([540, 1020], h24: true), "09:00 and 17:00")
    }

    func testDayTimelineDuration() {
        XCTAssertEqual(DayTimeline.duration(0), "0 min")
        XCTAssertEqual(DayTimeline.duration(45), "45 min")
        XCTAssertEqual(DayTimeline.duration(59), "59 min")
        XCTAssertEqual(DayTimeline.duration(60), "1 h")
        XCTAssertEqual(DayTimeline.duration(90), "1.5 h")
        XCTAssertEqual(DayTimeline.duration(100), "1.7 h")
        XCTAssertEqual(DayTimeline.duration(120), "2 h")
    }

    func testQuickSettingsSizesUseTheirOwnUnits() {
        // MB is 10^6 bytes, rounded to whole numbers.
        XCTAssertEqual(QuickSettingsText.megabytes(0), "0")
        XCTAssertEqual(QuickSettingsText.megabytes(1_499_999), "1")
        XCTAssertEqual(QuickSettingsText.megabytes(1_500_000), "2")
        XCTAssertEqual(QuickSettingsText.megabytes(250_000_000), "250")
        // GB is 2^30 bytes with one decimal, as Activity Monitor shows it.
        XCTAssertEqual(QuickSettingsText.gigabytes(0), "0.0")
        XCTAssertEqual(QuickSettingsText.gigabytes(1_073_741_824), "1.0")
        XCTAssertEqual(QuickSettingsText.gigabytes(1_610_612_736), "1.5")
        XCTAssertEqual(QuickSettingsText.gigabytes(1_000_000_000), "0.9")
    }

    func testQuickSettingsShortNamePillAndHourLabel() {
        XCTAssertEqual(QuickSettingsText.shortName("Ling-3.0-tiny-oQ6e"), "Ling")
        XCTAssertEqual(QuickSettingsText.shortName("org/Mellum-2.1"), "Mellum")
        XCTAssertEqual(QuickSettingsText.shortName("plain"), "plain")
        XCTAssertEqual(QuickSettingsText.shortName(""), "")

        XCTAssertEqual(QuickSettingsText.pill(0).period, "AM")
        XCTAssertEqual(QuickSettingsText.pill(0).time, "12:00")
        XCTAssertEqual(QuickSettingsText.pill(12).period, "PM")
        XCTAssertEqual(QuickSettingsText.pill(12).time, "12:00")
        XCTAssertEqual(QuickSettingsText.pill(13).time, "1:00")
        XCTAssertEqual(QuickSettingsText.hourLabel(0), "12 AM")
        XCTAssertEqual(QuickSettingsText.hourLabel(23), "11 PM")
    }

    func testHarborClockFollowsTheLocaleHourCycle() {
        let us = Locale(identifier: "en_US")
        let gb = Locale(identifier: "en_GB")
        XCTAssertFalse(HarborClock.uses24Hour(us))
        XCTAssertTrue(HarborClock.uses24Hour(gb))
        XCTAssertEqual(HarborClock.hour(15, locale: us), "3 PM")
        XCTAssertEqual(HarborClock.hour(15, locale: gb), "15:00")
        XCTAssertEqual(HarborClock.hour(-1, locale: us), "11 PM")
        XCTAssertEqual(HarborClock.hour(24, locale: us), "12 AM")

        let utc = TimeZone(identifier: "UTC")!
        let t = Double(15 * 3600 + 5 * 60)
        XCTAssertEqual(HarborClock.time(t, zone: utc, locale: us), "3:05 PM")
        XCTAssertEqual(HarborClock.time(t, zone: utc, locale: gb), "15:05")
        XCTAssertEqual(HarborClock.time(0, zone: utc, locale: gb), "00:00")
        // The zone is honoured, not the Mac's own.
        let plusTwo = TimeZone(secondsFromGMT: 7200)!
        XCTAssertEqual(HarborClock.time(t, zone: plusTwo, locale: gb), "17:05")
    }

    func testChatTitleFlattensAndTruncates() {
        XCTAssertEqual(ChatTitle.make(from: ""), "New chat")
        XCTAssertEqual(ChatTitle.make(from: "  \n\t "), "New chat")
        XCTAssertEqual(ChatTitle.make(from: "hello\n   world"), "hello world")
        let long = ChatTitle.make(from: String(repeating: "a", count: 70))
        XCTAssertEqual(long.count, 60)
        XCTAssertTrue(long.hasSuffix("…"))
        XCTAssertEqual(ChatTitle.make(from: String(repeating: "b", count: 60)), String(repeating: "b", count: 60))
    }

    func testChatMetaModelNamesAndProvenance() {
        var meta = ChatMeta()
        XCTAssertEqual(meta.provenanceLabel, "")
        meta.model = "mlx-community/Gemma-4-E4B-4bit"
        XCTAssertEqual(meta.shortModel, "Gemma-4-E4B")
        XCTAssertEqual(meta.provenanceLabel, "Local · Gemma-4-E4B")
        meta.model = "Ling-3.0-tiny-oQ6e"
        XCTAssertEqual(meta.shortModel, "Ling-3.0-tiny")

        meta.route = "cloud"
        meta.model = "example-cloud-model"
        XCTAssertEqual(meta.provenanceLabel, "Cloud · example-cloud-model")
        meta.maskedEntitiesCount = 1
        XCTAssertEqual(meta.provenanceLabel, "Cloud · example-cloud-model (1 item masked)")
        meta.maskedEntitiesCount = 3
        XCTAssertEqual(meta.provenanceLabel, "Cloud · example-cloud-model (3 items masked)")

        for (role, label) in [("agent", "Tools"), ("fast", "Quick"), ("coding", "Coding"),
                              ("", ""), ("something-new", "General")] {
            meta.role = role
            XCTAssertEqual(meta.roleLabel, label, role)
        }

        XCTAssertNil(meta.duration)
        meta.startedAt = Date(timeIntervalSince1970: 100)
        meta.finishedAt = Date(timeIntervalSince1970: 102.5)
        XCTAssertEqual(meta.duration, 2.5)
    }

    func testStaleReminderDetailLine() {
        func ask(age: Int?, overdue: Bool = false, passed: String? = nil, context: String = "") -> StaleReminderAsk {
            StaleReminderAsk(sourceID: "r1", title: "Buy stamps", context: context, ageDays: age,
                             overdue: overdue, passedDate: passed)
        }
        XCTAssertEqual(ask(age: 1).detail, "Added 1 day ago")
        XCTAssertEqual(ask(age: 9, context: "Groceries").detail, "Added 9 days ago · Groceries")
        XCTAssertEqual(ask(age: 8, overdue: true, context: "Groceries").detail, "8 days overdue · Groceries")
        XCTAssertEqual(ask(age: 1, overdue: true).detail, "1 day overdue")
        // A passed date the title names wins over the age.
        XCTAssertEqual(ask(age: 3, passed: "10/30", context: "School").detail, "10/30 has passed · School")
        XCTAssertEqual(ask(age: nil, overdue: true).detail, "Overdue")
        XCTAssertEqual(ask(age: nil).detail, "No date")
    }

    func testBrowserHistoryLineDropsQueryFragmentAndSanitisesTitle() {
        let line = BrowserHistoryReader.formatLine(epochSecs: 1.5,
                                                   urlString: "https://example.com/a/b?token=invented#frag",
                                                   title: "Line one\nA|B")
        XCTAssertEqual(line, "1.5 | example.com | /a/b | Line one A/B")
        XCTAssertFalse(line?.contains("token") ?? true)
        XCTAssertEqual(BrowserHistoryReader.formatLine(epochSecs: 2, urlString: "https://example.com", title: ""),
                       "2.0 | example.com | / | ")
        XCTAssertNil(BrowserHistoryReader.formatLine(epochSecs: 1, urlString: "about:blank", title: "x"))
        XCTAssertNil(BrowserHistoryReader.formatLine(epochSecs: 1, urlString: "data:text/plain,hello", title: "x"))
        XCTAssertNil(BrowserHistoryReader.formatLine(epochSecs: 1, urlString: "not a url at all", title: "x"))
    }

    func testVideoSamplerFrameTimesAndWavHeader() {
        XCTAssertEqual(VideoSampler.frameTimes(duration: 0), [])
        XCTAssertEqual(VideoSampler.frameTimes(duration: -3), [])
        XCTAssertEqual(VideoSampler.frameTimes(duration: .nan), [])
        XCTAssertEqual(VideoSampler.frameTimes(duration: .infinity), [])
        XCTAssertEqual(VideoSampler.frameTimes(duration: 10, count: 0), [])
        XCTAssertEqual(VideoSampler.frameTimes(duration: 0.2), [0.1])
        XCTAssertEqual(VideoSampler.frameTimes(duration: 1), [0.25, 0.75])
        let long = VideoSampler.frameTimes(duration: 30)
        XCTAssertEqual(long.count, VideoSampler.maxFrames)
        XCTAssertTrue(long.allSatisfy { $0 > 0 && $0 < 30 })
        XCTAssertEqual(long, long.sorted())

        let header = VideoSampler.wavHeader(sampleRate: 16_000, channels: 1, bitsPerSample: 16, dataBytes: 1000)
        XCTAssertEqual(header.count, 44)
        XCTAssertEqual(String(data: header.subdata(in: 0..<4), encoding: .ascii), "RIFF")
        XCTAssertEqual(String(data: header.subdata(in: 8..<12), encoding: .ascii), "WAVE")
        XCTAssertEqual(String(data: header.subdata(in: 36..<40), encoding: .ascii), "data")
        func u32(_ offset: Int) -> UInt32 {
            let bytes = [UInt8](header)
            var value: UInt32 = 0
            for i in 0..<4 { value |= UInt32(bytes[offset + i]) << UInt32(8 * i) }
            return value
        }
        XCTAssertEqual(u32(4), 1036)        // RIFF chunk size = 36 + data
        XCTAssertEqual(u32(24), 16_000)     // sample rate
        XCTAssertEqual(u32(28), 32_000)     // byte rate = rate * blockAlign
        XCTAssertEqual(u32(40), 1000)       // data size
    }

    func testImageAndDocumentSizeLimits() {
        XCTAssertFalse(TextRecognizer.acceptableSize(width: nil, height: 100))
        XCTAssertFalse(TextRecognizer.acceptableSize(width: 0, height: 100))
        XCTAssertFalse(TextRecognizer.acceptableSize(width: 100, height: -1))
        XCTAssertTrue(TextRecognizer.acceptableSize(width: 8192, height: 4000))
        XCTAssertFalse(TextRecognizer.acceptableSize(width: 8193, height: 10))
        // Each side fits but the pixel count doesn't.
        XCTAssertFalse(TextRecognizer.acceptableSize(width: 8000, height: 6000))

        XCTAssertFalse(DocumentAttachment.tooLarge(bytes: 20 * 1024 * 1024))
        XCTAssertTrue(DocumentAttachment.tooLarge(bytes: 20 * 1024 * 1024 + 1))
    }
}
