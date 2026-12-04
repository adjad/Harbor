// Contract for Ask -> Ideate routing (app/Sources/HarborApp/IdeateRouting.swift).
// Pure logic: never launches Harbor or contacts its service. Every prompt is invented.
// Compile with IdeateKind.swift and IdeateRouting.swift.
import Foundation

@main
struct IdeateRoutingChecks {
    static func main() {
        var count = 0
        func fail(_ m: String) -> Never { fputs("FAIL: \(m)\n", stderr); exit(1) }
        func check(_ c: Bool, _ m: String) { count += 1; if !c { fail(m) } }
        func kind(_ text: String) -> IdeateKind? {
            if case .ideate(_, _, let k) = IdeateRoute.classify(text) { return k }
            return nil
        }

        let route: [(String, IdeateKind)] = [
            ("brainstorm names for a plant shop", .brainstorm),
            ("Brainstorm: a theme for my sister's birthday", .brainstorm),
            ("let's brainstorm a weekend project for two", .brainstorm),
            ("help me brainstorm ways to make mornings calmer", .brainstorm),
            ("can you brainstorm a podcast name about maps", .brainstorm),
            ("give me 10 ideas for a rainy day with kids", .brainstorm),
            ("some ideas for a garden party theme", .brainstorm),
            ("ideas for a short story about a lighthouse", .brainstorm),
            ("give me names for a bike repair shop", .brainstorm),
            ("come up with ideas for a team offsite", .brainstorm),
            ("taglines for a bakery that opens at dawn", .brainstorm),
            ("sketch out a plan for a birthday party", .sketch),
            ("please sketch out a short film in five scenes", .sketch),
            ("help me refine my idea for a study group app", .refine),
            ("poke holes in my idea: a lending library for tools", .refine),
            ("stress-test my idea of a weekly supper club", .refine),
        ]
        for (text, expected) in route {
            check(kind(text) == expected, "routes as \(expected): \(text)")
        }

        let stay = [
            "brainstorm",                                         // nothing to brainstorm about
            "give me ideas",
            "what is a good name for a cat",                      // a question
            "brainstorm replies to this email from my landlord",  // the person's own data
            "give me ideas for my calendar next week",
            "brainstorm names for this python function",          // code is Ask's
            "ideas for fixing this error in my script",
            "build a pomodoro timer web page with start/pause",   // building is no longer Ideate's
            "write a poem about rain",                            // plain writing stays in Ask
            "summarize the ideas in this article",
            "how do I come up with ideas faster",
            "tell me some ideas people had about mars",
            "/ask brainstorm names for a plant shop",
            "ask: give me 10 ideas for a party",
        ]
        for text in stay {
            check(IdeateRoute.classify(text) == .ask, "stays in Ask: \(text)")
        }

        // Ideate off: nothing routes.
        check(IdeateRoute.classify("brainstorm names for a plant shop", ideateEnabled: false) == .ask, "off means Ask")
        check(IdeateRoute.classify("/ideate a garden party", ideateEnabled: false) == .ask, "off means Ask, even forced")

        // Overrides.
        check(kind("/ideate a garden party") == .brainstorm, "/ideate forces it, Brainstorm by default")
        check(kind("/ideate sketch out a garden party") == .sketch, "/ideate keeps a named mode")
        check(IdeateRoute.classify("/ideate") == .ask, "/ideate alone opens the tab elsewhere, not a turn")
        check(IdeateRoute.classify("/ideatex brainstorm a garden party") == .ask || kind("/ideatex brainstorm a garden party") == nil,
              "/ideatex is not the command")
        check(IdeateRoute.promptBody("/ideate  a garden party ") == "a garden party", "the body drops /ideate")
        check(IdeateRoute.promptBody("ask: hello") == "hello" && IdeateRoute.promptBody(" plain ") == "plain", "other bodies")

        // Names.
        check(IdeateRoute.name(for: "brainstorm names for a plant shop") == "plant shop", "the name skips the ask")
        check(IdeateRoute.name(for: "give me 10 ideas") == "your idea", "never empty")
        check(IdeateRoute.name(for: String(repeating: "longword ", count: 20)).count <= 32, "at most 32 characters")

        // Hand-off lines.
        for k in IdeateKind.allCases {
            let line = IdeateRoute.handoffLine(.ideate(reason: "", ideaName: "x", kind: k))
            check(line.hasPrefix("Sent to Ideate") && !line.contains("build"), "a hand-off line for \(k)")
        }
        check(IdeateRoute.handoffLine(.ask).isEmpty, "no line for Ask")

        print("\(count) ideate routing checks passed.")
    }
}
