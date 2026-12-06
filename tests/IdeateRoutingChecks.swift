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
            // Near misses of an action or the person's own plans: still creative.
            ("brainstorm ways to remind me to drink water", .brainstorm),
            ("brainstorm things that remind me of home", .brainstorm),
            ("brainstorm songs that remind me to slow down", .brainstorm),
            ("brainstorm ways to remind kids to brush their teeth", .brainstorm),
            ("brainstorm ways to add it to the menu", .brainstorm),
            ("brainstorm ideas for a gift to send them to cheer them up", .brainstorm),
            ("brainstorm a gift to send to my aunt", .brainstorm),
            ("brainstorm a to-do list for moving house", .brainstorm),
            ("brainstorm a packing list for a camping trip", .brainstorm),
            ("brainstorm tasks for a scavenger hunt", .brainstorm),
            ("brainstorm ways to make my to-do list less overwhelming", .brainstorm),
            ("brainstorm an agenda for a team offsite", .brainstorm),
            ("brainstorm a dinner menu for tonight", .brainstorm),
            ("brainstorm ideas for my weekend", .brainstorm),
            ("brainstorm ways to brighten my day", .brainstorm),
            ("give me ideas for a fun day out tomorrow", .brainstorm),
            ("brainstorm ideas for my sister's birthday tomorrow", .brainstorm),
            ("sketch out a short film about my day at the beach", .sketch),
            ("sketch out my weekend in the mountains", .sketch),
            ("sketch out a morning routine for a new puppy", .sketch),
            ("sketch out a day trip itinerary for paris", .sketch),
            ("brainstorm features for my todo app", .brainstorm),
            ("brainstorm a name for my to-do list app", .brainstorm),
            ("brainstorm a logo with post-its and markers", .brainstorm),
            // A verb that is a noun or a participle here, not a request.
            ("brainstorm ways to cut costs and save money", .brainstorm),
            ("brainstorm ideas for a play, set in victorian london", .brainstorm),
            ("brainstorm ideas for a cafe and book shop", .brainstorm),
            ("brainstorm ideas for a picnic and order of games", .brainstorm),
            ("brainstorm a story; set during a storm", .brainstorm),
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
            // A request to do something, or about the person's own day and lists, is Ask's.
            "brainstorm birthday gift ideas for my mom and remind me friday",
            "brainstorm gift ideas and then remind me on sunday",
            "brainstorm ideas, remind me tomorrow",
            "come up with ideas for dinner and remind us at five",
            "brainstorm a toast and send it to my brother",
            "brainstorm names for the dog and add them to my shopping list",
            "sketch out my day tomorrow",
            "help me rough out my day today",
            "sketch out my week",
            "sketch out a plan for my week ahead",
            "give me ideas for my to-do list",
            "brainstorm what to add to my todo list",
            "brainstorm things for my to do list",
            "give me ideas for my tasks this week",
            "brainstorm gift ideas and remind sam friday",
            "brainstorm a toast and send it",
            "brainstorm names for the band and add to my list",
            "brainstorm captions, then post them",
            "brainstorm a playlist and save it",
            "brainstorm party themes and share them with the group",
            "brainstorm a recipe and order the ingredients",
            "brainstorm gift ideas and book a table",
            "brainstorm gift ideas and book dinner for friday",
            "brainstorm a picnic menu and order pizza",
            "brainstorm a toast, set the table",
            "brainstorm a dinner plan and also set a timer",
            "brainstorm a plan for my day tomorrow",
            "come up with ideas for my weekend this saturday",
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

        // With an Ask conversation under way, a follow-up that points back at it stays in Ask:
        // Ideate can't see that conversation. With none, the same words route as before.
        let pointsBack = [
            "brainstorm replies to that",
            "give me ideas for how to answer her",
            "brainstorm names for it",
            "brainstorm a reply to him",
            "sketch out a plan for that",
            "brainstorm ways to improve it",
            "give me some ideas for this",
            "brainstorm more like those",
            "brainstorm ideas based on the above",
            "brainstorm more names like what you suggested",
            "help me refine this idea",
            "poke holes in this idea",
            "brainstorm names for this one",
            "brainstorm replies to that, keep them short",
            "brainstorm ways to respond to them?",
            "come up with ideas for that",
            "brainstorm a comeback to this.",
            "brainstorm alternatives to your answer",
            "give me a few ideas for that",
            "brainstorm ideas based on that",
            "brainstorm a title for it",
            "brainstorm what to say to her",
        ]
        for text in pointsBack {
            check(IdeateRoute.classify(text, askHasContext: true) == .ask, "in a conversation, stays in Ask: \(text)")
            check(kind(text) != nil, "with no conversation, still routes: \(text)")
        }
        // A prompt that names its own thing routes in a conversation too.
        let standsAlone = [
            "brainstorm names for a shop that sells plants",
            "brainstorm ideas for this weekend",
            "brainstorm ideas for her birthday",
            "brainstorm ways to make it fun for kids",
            "brainstorm picnic games, frisbee and things like that",
            "brainstorm picnic games like frisbee or something like that",
            "brainstorm a new dessert and ways to make kids love it",
            "brainstorm a name for my cafe and a logo for it",
            "help me refine this idea: a lending library for tools",
            "brainstorm names like this: bean there, brew haven",
            "brainstorm ideas for the above-ground pool party",
            "brainstorm what it's like to live on mars",
            "brainstorm a story about a dog and its owner",
            "brainstorm ideas for a podcast, something like this",
            "brainstorm 5 taglines about it and more",
            "brainstorm a cake design with a dinosaur on it",
            "brainstorm sandwiches with cheese in them",
            "brainstorm a gift for a teacher to thank her",
            "brainstorm a song for my mom's birthday to sing to her",
            "brainstorm a lullaby for a baby to sing to him",
            "brainstorm questions to ask a new hire to get to know him",
            "brainstorm ways to tell a friend I miss her",
            "brainstorm a slogan for a bakery to put on it",
            "brainstorm a nickname for my boyfriend to call him",
            "brainstorm names for this cafe to make it pop",
            "brainstorm a playlist to cheer her up",
        ]
        for text in standsAlone {
            check(kind(text) != nil && IdeateRoute.classify(text, askHasContext: true) == IdeateRoute.classify(text),
                  "names its own thing, routes in a conversation too: \(text)")
        }
        for (text, _) in route {
            check(IdeateRoute.classify(text, askHasContext: true) == IdeateRoute.classify(text),
                  "a conversation doesn't change a self-contained ask: \(text)")
        }
        check(kind("/ideate brainstorm replies to that") != nil
              && IdeateRoute.classify("/ideate brainstorm replies to that", askHasContext: true) != .ask,
              "/ideate still forces it in a conversation")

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

        // Ideate's length limit, counted as the service counts (Unicode scalars, Python's len).
        check(IdeateRoute.promptLimit == 8000, "the service's PROMPT_CHARS")
        check(IdeateRoute.fits(String(repeating: "a", count: 8000)), "8,000 characters fit")
        check(!IdeateRoute.fits(String(repeating: "a", count: 8001)), "8,001 characters don't")
        check(IdeateRoute.fits(String(repeating: "e\u{301}", count: 4000)), "4,000 accented letters are 8,000 scalars")
        check(!IdeateRoute.fits(String(repeating: "e\u{301}", count: 4001)),
              "4,001 accented letters are 8,002 scalars, as the service counts them")
        check(IdeateRoute.fits("brainstorm names for a plant shop"), "an ordinary prompt fits")
        check(!IdeateRoute.tooLongLine.isEmpty && IdeateRoute.tooLongLine.contains("8,000"), "the line says the limit")

        print("\(count) ideate routing checks passed.")
    }
}
