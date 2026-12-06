import Foundation

/// Later on a Brief row (NeedsYouActionsModel): the row hides until tomorrow
/// morning, then comes back by itself. Client-only: the service never hears of
/// it, so the reminder, mail or text is untouched. Pure logic, checked by
/// tests/NeedsYouActionChecks.swift without the app.
///
/// "Tomorrow morning" is the start of the person's working hours on that day
/// when they set them (UserHours.isSet) and that day is one of their working
/// days; otherwise 8:00, or the end of their quiet hours when 8:00 falls
/// inside them. Wall-clock times on the calendar given, so a
/// daylight-saving change in between doesn't move it by an hour.
enum NeedsYouSnooze {
    /// When the person's hours aren't known or don't start that morning.
    static let fallbackMinute = 8 * 60
    /// Before this hour it is still last night: Later at 00:30 means the coming
    /// morning, not the one a day after.
    static let lateNightHour = 4

    /// The minute after midnight Later brings a row back on a day, by the
    /// service's weekday numbering (Monday is 0). A window that wraps midnight
    /// starts in the evening, so it isn't a morning. With no working start that
    /// day, 8:00, moved to when quiet hours end if it falls inside them.
    static func morningMinute(hours: UserHours?, weekday: Int) -> Int {
        guard let hours else { return fallbackMinute }
        if hours.isSet, hours.workingDays.contains(weekday), hours.working.start < hours.working.end {
            return hours.working.start
        }
        let quiet = hours.quiet
        guard !hours.quietIsOff, quiet.end < 1440, isInside(fallbackMinute, quiet) else { return fallbackMinute }
        return quiet.end
    }

    /// Whether `minute` is in the window, its end not included; a window may wrap midnight.
    static func isInside(_ minute: Int, _ window: UserHours.Window) -> Bool {
        window.start < window.end
            ? window.start <= minute && minute < window.end
            : minute >= window.start || minute < window.end
    }

    /// When a row snoozed at `now` comes back: always after `now`.
    static func until(now: Date, hours: UserHours?, calendar: Calendar) -> Date {
        let today = calendar.startOfDay(for: now)
        let first = calendar.component(.hour, from: now) < lateNightHour ? 0 : 1
        for step in first...(first + 1) {
            // Noon of that day, then only its date: a day with no midnight
            // (a daylight-saving change at 00:00) still names the right day.
            guard let noon = calendar.date(byAdding: DateComponents(day: step, hour: 12), to: today) else { continue }
            let day = calendar.dateComponents([.year, .month, .day, .weekday], from: noon)
            let minute = morningMinute(hours: hours, weekday: ((day.weekday ?? 2) + 5) % 7)
            var wall = DateComponents(year: day.year, month: day.month, day: day.day,
                                      hour: minute / 60, minute: minute % 60)
            wall.calendar = calendar
            wall.timeZone = calendar.timeZone
            if let date = calendar.date(from: wall), date > now { return date }
        }
        return now.addingTimeInterval(86_400)
    }

    /// Whether a row (by NeedsYouRow.snoozeKey) is still away at `now`.
    static func isSnoozed(_ key: String, in snoozed: [String: Double], now: Date) -> Bool {
        (snoozed[key] ?? 0) > now.timeIntervalSince1970
    }

    /// The Top 3 as shown: the candidates in order, less the rows cleared or put
    /// off, then the first `limit`. Hidden rows leave before the cut, so the
    /// next candidate fills a row put off with Later.
    static func shown(_ candidates: [BriefDetail.Line], limit: Int = 3,
                      isHidden: (NeedsYouRow) -> Bool) -> [BriefDetail.Line] {
        Array(candidates.filter { line in line.need.map { !isHidden($0) } ?? true }.prefix(limit))
    }

    /// The snoozes still running at `now`; the rest have come back.
    static func pruned(_ snoozed: [String: Double], now: Date) -> [String: Double] {
        snoozed.filter { $0.value > now.timeIntervalSince1970 }
    }

    /// The first Later (build 174) keyed a Day reminder in the to-do list on its
    /// id and due minute; it now shares the Needs you item's key, which needs a
    /// fingerprint the stored key doesn't hold. Such a snooze is carried over to
    /// the item's id alone, so it stays away until its morning after the update.
    static func carriedOver(_ snoozed: [String: Double]) -> [String: Double] {
        let old = "later:" + NeedsYouRow.needsYouRoute + "/"
        var out: [String: Double] = [:]
        for (key, until) in snoozed {
            if key.hasPrefix(old), let at = key.lastIndex(of: "@") {
                let id = String(key[key.index(key.startIndex, offsetBy: old.count)..<at])
                let carried = carriedKey(route: NeedsYouRow.needsYouRoute, id: id)
                out[carried] = max(out[carried] ?? 0, until)
            } else {
                out[key] = max(out[key] ?? 0, until)
            }
        }
        return out
    }

    /// A carried-over snooze's key: the row's route and id, any wording.
    static func carriedKey(route: String, id: String) -> String { "later-id:" + route + "/" + id }
}

/// Where Later's snoozes are kept between launches: `[snoozeKey: until]`,
/// seconds since 1970.
struct NeedsYouSnoozeStore {
    var load: () -> [String: Double]
    var save: ([String: Double]) -> Void

    static let defaultsKey = "harbor.needsYouLater"

    static func defaults(_ defaults: UserDefaults = .standard) -> NeedsYouSnoozeStore {
        NeedsYouSnoozeStore(
            load: {
                (defaults.dictionary(forKey: defaultsKey) ?? [:]).compactMapValues { ($0 as? NSNumber)?.doubleValue }
            },
            save: { snoozed in
                if snoozed.isEmpty { defaults.removeObject(forKey: defaultsKey) } else { defaults.set(snoozed, forKey: defaultsKey) }
            })
    }

    /// Kept in memory only: render fixtures and checks never read or write the person's.
    static func memory(_ initial: [String: Double] = [:]) -> NeedsYouSnoozeStore {
        final class Box { var value: [String: Double]; init(_ value: [String: Double]) { self.value = value } }
        let box = Box(initial)
        return NeedsYouSnoozeStore(load: { box.value }, save: { box.value = $0 })
    }
}
