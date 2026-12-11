import Foundation

// Inert stand-in: parser checks never build the SwiftUI body or invoke actions.
enum ScriptRunner {
    struct RunTarget { let icon: String; let label: String; let runsScript: Bool }
    static func runTarget(forLang: String) -> RunTarget? { nil }
    static func copy(_ text: String) { fatalError("Markdown parser checks must not copy") }
    static func perform(_ target: RunTarget, code: String) { fatalError("Markdown parser checks must not run code") }
    static func runInTerminalConfirmed(_ target: RunTarget, code: String) { fatalError("Markdown parser checks must not run code") }
    static func confirmationSentence(for target: RunTarget) -> String { "" }
}

@main
struct MarkdownChecks {
    static var assertions = 0

    static func check(_ condition: @autoclosure () -> Bool, _ message: String) {
        guard condition() else {
            FileHandle.standardError.write(Data("FAIL: \(message)\n".utf8))
            exit(1)
        }
        assertions += 1
    }

    static func parse(_ text: String) -> [MarkdownView.Block] {
        MarkdownView(text: text).blocks()
    }

    static func kindNames(_ blocks: [MarkdownView.Block]) -> [String] {
        blocks.map { block in
            switch block.kind {
            case .paragraph: return "paragraph"
            case .table: return "table"
            case .list: return "list"
            case .code: return "code"
            case .heading: return "heading"
            }
        }
    }

    static func paragraphBodies(_ blocks: [MarkdownView.Block]) -> [String] {
        blocks.filter {
            if case .paragraph = $0.kind { return true }
            return false
        }.map(\.body)
    }

    static func visibleText(_ blocks: [MarkdownView.Block]) -> String {
        blocks.map { block in
            switch block.kind {
            case .paragraph, .code, .heading:
                return block.body
            case .table:
                return block.tableRows.flatMap { $0 }.joined(separator: " ")
            case .list:
                return block.listItems.map(\.text).joined(separator: " ")
            }
        }.joined(separator: "\n")
    }

    static func withoutPipeSyntax(_ text: String) -> String {
        String(text.filter { $0 != "|" && !$0.isWhitespace })
    }

    static func isFixtureSeparator(_ line: String) -> Bool {
        let trimmed = line.trimmingCharacters(in: .whitespaces)
        guard trimmed.hasPrefix("|"), trimmed.hasSuffix("|") else { return false }
        let cells = trimmed.dropFirst().dropLast().split(separator: "|", omittingEmptySubsequences: false)
        return !cells.isEmpty && cells.allSatisfy { cell in
            let dashes = cell.filter { $0 == "-" }.count
            return dashes >= 2 && cell.allSatisfy { $0.isWhitespace || $0 == "-" || $0 == ":" }
        }
    }

    static func solitaryPipeAndOrderingChecks() {
        let solitary = parse("| A | B |")
        check(kindNames(solitary) == ["paragraph"], "solitary pipe line must be a paragraph")
        check(paragraphBodies(solitary) == ["| A | B |"], "solitary pipe line at end must remain intact")

        let beforeProse = parse("| A | B |\nThen ordinary prose.")
        check(kindNames(beforeProse) == ["paragraph", "paragraph"], "pipe candidate before prose keeps block order")
        check(paragraphBodies(beforeProse) == ["| A | B |", "Then ordinary prose."], "pipe candidate before prose remains intact")

        let beforeList = parse("| A | B |\n- list item")
        check(kindNames(beforeList) == ["paragraph", "list"], "pipe candidate before a list keeps block order")
        check(paragraphBodies(beforeList) == ["| A | B |"], "pipe candidate before a list remains intact")
        check(beforeList.last?.listItems.map(\.text) == ["list item"], "list item remains readable after pipe prose")

        let beforeCode = parse("| A | B |\n```swift\nlet pipe = \"|\"\n```")
        check(kindNames(beforeCode) == ["paragraph", "code"], "pipe candidate before code keeps block order")
        check(paragraphBodies(beforeCode) == ["| A | B |"], "pipe candidate before code remains intact")
        check(beforeCode.last?.body == "let pipe = \"|\"", "code following pipe prose remains intact")
    }

    static func tableValidationChecks() {
        let valid = parse("Before\n| Task | Time |\n| --- | --- |\n| Review | 10:00 |\nAfter")
        check(kindNames(valid) == ["paragraph", "table", "paragraph"], "valid table keeps surrounding prose order")
        check(paragraphBodies(valid) == ["Before", "After"], "surrounding prose remains intact")
        check(valid.count == 3 && valid[1].tableRows == [["Task", "Time"], ["Review", "10:00"]], "valid table retains its header and data cells")

        let noSeparator = parse("| apples | pears |\n| oranges | plums |")
        check(kindNames(noSeparator) == ["paragraph"], "two pipe lines without separator remain prose")
        check(paragraphBodies(noSeparator) == ["| apples | pears |\n| oranges | plums |"], "two pipe lines without separator retain all text")

        let malformed = parse("| A | B |\n| --x | ---- |")
        check(kindNames(malformed) == ["paragraph"], "malformed separator does not make a table")
        check(paragraphBodies(malformed) == ["| A | B |\n| --x | ---- |"], "malformed table candidate retains all text")

        let headerOnly = parse("| A | B |\n| --- | --- |")
        check(kindNames(headerOnly) == ["table"], "header and valid separator remain a table without data rows")
        check(headerOnly.first?.tableRows == [["A", "B"]], "header-only table retains its header")

        let partialRow = parse("| A | B |\n| --- | --- |\n| incomplete")
        check(kindNames(partialRow) == ["table", "paragraph"], "partial row after a table remains prose")
        check(partialRow.first?.tableRows == [["A", "B"]], "table remains intact before a partial row")
        check(paragraphBodies(partialRow) == ["| incomplete"], "partial data row remains readable")
    }

    static func growingPrefixChecks() {
        let source = "| Header | Value |\n| --- | --- |\n| alpha | beta |"
        for length in 1...source.count {
            let prefix = String(source.prefix(length))
            let lines = prefix.components(separatedBy: "\n")
            let expectedLines = lines.enumerated().compactMap { index, line -> String? in
                index == 1 && isFixtureSeparator(line) ? nil : line
            }
            let expected = withoutPipeSyntax(expectedLines.joined())
            let actual = withoutPipeSyntax(visibleText(parse(prefix)))
            check(actual == expected, "growing table prefix \(length) preserves arrived content (expected \(expected), got \(actual))")
        }
    }

    static func existingMarkdownChecks() {
        let blocks = parse("- first\n1. second\n\n```swift\nlet pipe = \"|\"\n```\n\nx^2<br>next")
        check(kindNames(blocks) == ["list", "code", "paragraph"], "list, code, and prose block kinds stay compatible")
        check(blocks[0].listItems.map(\.marker) == ["•", "1."], "bulleted and numbered list markers stay compatible")
        check(blocks[0].listItems.map(\.text) == ["first", "second"], "list text stays compatible")
        check(blocks[1].codeLang == "swift" && blocks[1].body == "let pipe = \"|\"", "fenced code containing a pipe stays unchanged")
        check(blocks[2].body == "x²\nnext", "math superscripts and HTML line breaks stay compatible")

        // The render path remembers a reply's blocks; it must match a fresh parse,
        // including for a reply that keeps growing.
        func same(_ a: [MarkdownView.Block], _ b: [MarkdownView.Block]) -> Bool {
            kindNames(a) == kindNames(b) && a.map(\.body) == b.map(\.body) && a.map(\.tableRows) == b.map(\.tableRows)
                && a.map { $0.listItems.map { $0.marker } } == b.map { $0.listItems.map { $0.marker } }
                && a.map { $0.listItems.map { $0.text } } == b.map { $0.listItems.map { $0.text } }
        }
        let reply = "Intro\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n- item"
        let view = MarkdownView(text: reply)
        // First ask parses; the second is served from the short-lived tier; the third from the cache.
        for pass in 1...3 {
            check(same(view.cachedBlocks(), view.blocks()), "cached blocks match a fresh parse on pass \(pass)")
        }
        let grown = MarkdownView(text: reply + "\n\n```\ncode\n```")
        check(same(grown.cachedBlocks(), grown.blocks()), "grown text is parsed, not served stale")
    }

    static func mathChecks() {
        func body(_ text: String) -> String { visibleText(parse(text)) }
        func same(_ text: String, _ message: String) {
            check(body(text) == text, "\(message): \(body(text))")
        }

        // The reply that prompted this, in all four delimiters.
        check(body("$$\\hat{y} = \\beta_0 + \\beta_1 x$$") == "ŷ = β₀ + β₁ x", "display dollars")
        check(body("\\[\\hat{y} = \\beta_0\\]") == "ŷ = β₀", "display brackets")
        check(body("where $\\beta_1$ is the slope") == "where β₁ is the slope", "inline dollars")
        check(body("where \\(\\beta_1\\) is the slope") == "where β₁ is the slope", "inline parens")

        // List items and table cells convert too, inside bold.
        let items = parse("*   **$\\hat{y}$** is the prediction")
        check(items[0].listItems.first?.text == "**ŷ** is the prediction", "math in a bold list item")
        let table = parse("| term | meaning |\n|---|---|\n| $\\beta_0$ | intercept |")
        check(table[0].tableRows[1][0] == "β₀", "math in a table cell")

        // Display math stands on its own line, even mid-sentence or across lines.
        check(body("So:\n$$\nE = mc^2\n$$\nDone") == "So:\nE = mc²\nDone", "multi-line display")
        check(body("So $$a = b$$ then") == "So\na = b\nthen", "mid-sentence display is its own line")
        check(body("Thus $$a = b$$.") == "Thus\na = b.", "punctuation stays with the formula")

        // Common notation.
        check(body("$\\frac{1}{n}$") == "1/n", "plain fraction")
        check(body("$\\frac{a+b}{2}$") == "(a+b)/2", "compound fraction keeps its parentheses")
        check(body("$\\sqrt{x}$ and $\\sqrt{x+1}$") == "√x and √(x+1)", "roots")
        check(body("$\\sum_{i=1}^{n} x_i$") == "Σᵢ₌₁ⁿ xᵢ", "sum with limits")
        check(body("$a \\leq b \\neq c \\cdot d$") == "a ≤ b ≠ c · d", "operators")
        check(body("$\\bar{x}$") == "x̄", "bar")
        check(body("$\\mathbb{R}^2$") == "ℝ²", "blackboard bold")
        check(body("$x_{ab,c}$") == "x\\_(ab,c)", "no glyph falls back to notation")
        check(body("$\\left( a \\right)$") == "( a )", "sizing commands disappear")
        check(body("$\\text{slope} = 2$") == "slope = 2", "text wrapper")
        check(body("$\\unknowncmd{x}$") == "unknowncmdx", "an unknown command loses only its backslash")
        check(inlineEscapeSurvives(), "a formula's underscore is not Markdown emphasis")

        // Prices and other dollars are prose.
        same("It costs $5 and $10 today", "two prices")
        same("Between $5-$10 or $5/$10", "price ranges")
        same("$20/month and $30/month", "monthly prices")
        same("Pay $100 for the US$", "prose between dollars")
        same("Use $HOME/$PATH and echo $a$b", "shell variables")
        same("That costs $$ and $$ more", "dollar slang")
        // A price level ($$, $$$) is never a delimiter: both of its dollars stay as written,
        // in lists, table cells and sentences, finished or still streaming.
        let priced = ["- **Bella Napoli** ($$) - Italian, great for groups\n- **Sushi Zen** ($$$) - omakase",
                      "Try **Luigi's** ($$) - a family-run trattoria.",
                      "Luigi's ($$, family-run) or Sushi Zen ($$$, omakase)",
                      "- Bella — $$ — Italian, family-run\n- Sushi — $$$ — Japanese",
                      "Price range: $$-$$$ - book ahead", "$$/$$$ - mid-range",
                      "- A: $$ - Italian\n- B: $$ - pizza",
                      "- Bella · $$ · Italian, family-run\n- Sushi · $$ · Japanese",
                      "Bella · $$ · family-run · Sushi · $$ · Japanese",
                      "| Bella | $$ | Italian, family-run |\n| Sushi | $$ | Japanese |",
                      "Bella is $$ and family-run; Sushi is $$ too.",
                      "Bella is $$. Sushi-Zen is $$ too.",
                      "Try Luigi's — $$ - a family-run trattoria.",
                      "Key: $$ = mid-range, $$$ = pricey", "Price: $$ to $$$",
                      "- **Bella** – Italian – $$\n- **Sushi** – Japanese – $$$",
                      "Sushi ($$$) - omakase\n- Bella ($$) - Italian",
                      "1. Bella — $$ (Italian, family-run)\n2. Sushi — $$ (Japanese)"]
        for text in priced {
            check(prettifyMath(text) == text && prettifyMath(text, forSpeech: true) == text,
                  "a price level stays as written: \(prettifyMath(text))")
        }
        // (An equals sign before a "$$$" whose third dollar has not arrived reads as a formula.)
        for text in priced where !text.hasPrefix("Key:") {
            for count in 0...text.count {
                let partial = String(text.prefix(count))
                check(prettifyMath(partial) == partial, "a price level while streaming: \(prettifyMath(partial))")
            }
        }
        let restaurants = parse("- **Bella Napoli** ($$) - Italian, great for groups\n- **Sushi Zen** ($$$) - omakase")
        check(kindNames(restaurants) == ["list"] && restaurants[0].listItems.map(\.text)
              == ["**Bella Napoli** ($$) - Italian, great for groups", "**Sushi Zen** ($$$) - omakase"],
              "a priced restaurant list keeps both items: \(visibleText(restaurants))")
        let pricedTable = parse("| Place | Price |\n|---|---|\n| Bella | $$ |\n| Sushi-Zen | $$ |")
        check(kindNames(pricedTable) == ["table"]
              && pricedTable[0].tableRows == [["Place", "Price"], ["Bella", "$$"], ["Sushi-Zen", "$$"]],
              "priced table cells: \(visibleText(pricedTable))")
        // Display math beside a price, back to back, in plain words, or with its dollars
        // on lines of their own still converts, and as one formula, not "$" + inline math + "$".
        check(body("Cheap ($$) or see $$a = b$$") == "Cheap ($$) or see\na = b", "a price level before display math")
        check(body("$$x^2$$$$y^2$$") == "x²\ny²", "two display formulas back to back: \(body("$$x^2$$$$y^2$$"))")
        check(body("$$a+b$$$5") == "a+b\n$5", "display math before a price: \(body("$$a+b$$$5"))")
        check(body("$$revenue - cost$$") == "revenue - cost", "display math in words: \(body("$$revenue - cost$$"))")
        check(body("$$x + abc$$") == "x + abc", "a three-letter name in display math: \(body("$$x + abc$$"))")
        check(body("$$ revenue - cost $$") == "revenue - cost", "spaced display math on its own line")
        // A spaced formula in words mid-line, with no prose punctuation between its dollars.
        check(body("Total $$ price + tax $$.") == "Total\nprice + tax.",
              "spaced display math in words mid-line: \(body("Total $$ price + tax $$."))")
        check(body("Formula: $$ rate - fee $$") == "Formula:\nrate - fee",
              "spaced display math after a colon: \(body("Formula: $$ rate - fee $$"))")
        check(body("The profit is $$ revenue - cost $$") == "The profit is\nrevenue - cost",
              "spaced display math ending the line: \(body("The profit is $$ revenue - cost $$"))")
        check(body("The formula is $$\nE = mc^2\n$$") == "The formula is\nE = mc²",
              "display dollars on lines of their own after prose: \(body("The formula is $$\nE = mc^2\n$$"))")
        check(body("$$\na^2 + b^2 = c^2\n$$ where c is the long side") == "a² + b² = c²\nwhere c is the long side",
              "display dollars on their own lines, prose after the closer")
        check(body("Paid \\$5 for $x$") == "Paid \\$5 for x", "an escaped dollar is not a delimiter")
        check(body("It is $5 and $x^2$ later") == "It is $5 and x² later", "a price before real math")
        check(body("See \\[1\\] and \\[link\\](u)") == "See \\[1\\] and \\[link\\](u)", "escaped brackets stay prose")

        // A caret version range is not an exponent, in prose or in a table cell;
        // bare exponents, a full stop after one included, still convert.
        for version in ["upgrade to ^5.0.1", "Pin react@^18.2.0 and lodash ^4.17.21", "\"^4.17.21\"",
                        "^5.0.1", "v^1.0", "x^2.5 is not x squared", "x^{18}.2"] {
            same(version, "a version range stays as written")
        }
        let versions = parse("| package | range |\n|---|---|\n| react | ^18.2.0 |")
        check(versions[0].tableRows[1][1] == "^18.2.0", "a version range in a table cell: \(versions[0].tableRows[1])")
        let exponents = [("x^2", "x²"), ("a^n", "aⁿ"), ("3^-2", "3⁻²"), ("x^{12}", "x¹²"), ("e^i", "eⁱ"),
                         ("(a+b)^2", "(a+b)²"), ("so it is x^2.", "so it is x²."), ("x^2. Then", "x². Then"),
                         ("x^2, y^3", "x², y³"), ("cm^3 and m^2/s", "cm³ and m²/s"), ("10^-3.", "10⁻³."),
                         ("2^3^2", "2³²"), ("x^2...", "x²..."), ("lodash ^4.17.21 and x^2", "lodash ^4.17.21 and x²")]
        for (text, shown) in exponents {
            check(body(text) == shown, "\(text) still reads \(shown): \(body(text))")
        }
        // A caret after "@" or "~" is a range, and so is one with nothing to raise before ".x";
        // an exponent before ".x" or closing emphasis still converts.
        for version in ["npm install react@^18", "update to ^1.x of the plugin", "^0.x", "~^1", "^1.X",
                        "pin lodash@^4 and react@^18", "^2.x.x", "react@^18, react-dom@^18.", "\"react\": \"^1.x\"",
                        "@types/node@^20", "version=^1.x", "(^1.x)", "range: ^1.x", "^1.x-beta"] {
            check(prettifyMath(version) == version, "a version range stays as written: \(prettifyMath(version))")
        }
        let raised = [("x^2.x", "x².x"), ("(a+b)^2.x", "(a+b)².x"), ("x^{2}.x", "x².x"), ("*so it is x^2.*", "*so it is x².*"),
                      ("**x^2.**", "**x².**"), ("a@b^2", "a@b²"), ("x ~ y^2", "x ~ y²"), ("x^2.xyz", "x².xyz"),
                      ("e^2.Xavier", "e².Xavier"), ("2^10 bytes", "2¹⁰ bytes"), ("x^n.", "xⁿ."), ("x^{2}.", "x².")]
        for (text, shown) in raised {
            check(prettifyMath(text) == shown, "\(text) still reads \(shown): \(prettifyMath(text))")
        }

        // Code is never touched, in either form.
        same("Run `$x$` and `\\frac{a}{b}` and `x^2` here", "inline code")
        same("Unclosed `$\\beta$", "an inline code span still streaming")
        let fenced = parse("$x$\n```\n$$\\beta$$ costs $5 x^2\n```\n$y$")
        check(fenced.filter { if case .code = $0.kind { return true }; return false }.first?.body
              == "$$\\beta$$ costs $5 x^2", "fenced code")
        check(paragraphBodies(fenced) == ["x", "y"], "prose around a fence still converts")
        check(parse("```\n$$\\beta").first?.body == "$$\\beta", "a fence still streaming")

        // While streaming: never a crash, no half command, and a price is never
        // converted on the way to its final form.
        check(body("$$\\hat{y} = \\beta_0 + \\bet") == "ŷ = β₀ +", "unclosed display, command still arriving")
        check(body("$$a = b$") == "a = b", "half a closing delimiter")
        check(body("\\[a = b") == "a = b", "unclosed display bracket")
        check(body("\\(\\beta") == "β", "unclosed inline parens")
        check(body("where $\\beta_1 is") == "where β₁ is", "an unclosed backslash command can't be a price")
        check(body("$$\\frac{a}{") == "a/", "unclosed group")
        check(body("Text\n\n$$a = b\n\nNext") == "Text\n\na = b\n\nNext", "unclosed display stops at the paragraph")
        same("It costs $5", "an unclosed price")
        same("It costs $", "a lone dollar")
        same("$$", "a lone double dollar")
        let formula = "Slope $\\beta_1$ costs $5 in $$\\hat{y} = \\frac{a}{b}$$ and \\(x^2\\) `$z$`"
        for count in 0...formula.count { _ = parse(String(formula.prefix(count))) }
        check(body(formula) == "Slope β₁ costs $5 in\nŷ = a/b\nand x² `$z$`", "the finished stream")

        // Read-aloud gets the same symbols, without Markdown escapes.
        // A model stuck in a loop: no crash, however deep, finished or still streaming.
        for loop in ["\\frac{", "\\sqrt", "{", "x^{", "\\hat{", "\\frac{a}{", "\\text{"] {
            let deep = String(repeating: loop, count: 50_000)
            for reply in ["$$" + deep + "$$", "\\[" + deep] {
                check(!prettifyMath(reply, forSpeech: true).isEmpty || loop == "{", "survives \(loop) repeated")
            }
        }
        let real = #"$\frac{\sqrt{x^{2}+\frac{1}{\hat{y}_{i}}}}{2}$"#
        check(prettifyMath(real, forSpeech: true) == "(√(x²+1/ŷᵢ))/2", "real nesting reads as before: \(prettifyMath(real, forSpeech: true))")
        check(prettifyMath("$x_{ab,c}$", forSpeech: true) == "x_(ab,c)", "speech has no escapes")
        check(prettifyMath("$x_{ab,c}$") == "x\\_(ab,c)", "display text escapes for the Markdown pass")
    }

    static func inlineEscapeSurvives() -> Bool {
        let opts = AttributedString.MarkdownParsingOptions(interpretedSyntax: .inlineOnlyPreservingWhitespace)
        guard let parsed = try? AttributedString(markdown: prettifyMath("$a*b*c_{xy,z}$"), options: opts) else { return false }
        return String(parsed.characters) == "a*b*c_(xy,z)"
    }

    /// An answer's inline Markdown after the link rule: its visible text and
    /// the destination of every run that is still a link.
    static func rendered(_ markdown: String) -> (text: String, links: [URL]) {
        let opts = AttributedString.MarkdownParsingOptions(interpretedSyntax: .inlineOnlyPreservingWhitespace)
        guard let parsed = try? AttributedString(markdown: markdown, options: opts) else {
            check(false, "inline Markdown must parse: \(markdown)")
            return ("", [])
        }
        let safe = MarkdownLinks.safe(parsed)
        return (String(safe.characters), safe.runs.compactMap { $0.link })
    }

    /// A link built by hand, so the rule is checked whatever the parser makes of a scheme.
    static func built(_ label: String, _ destination: String) -> AttributedString {
        var text = AttributedString(label)
        text.link = URL(string: destination)
        return text
    }

    // An answer can repeat text Harbor read, and a click shows only the label: a link
    // may open a web page and nothing else, and never one its own label disowns.
    static func linkChecks() {
        // Web links keep working, with their label.
        let plain = rendered("See [x](https://example.com) for more.")
        check(plain.text == "See x for more." && plain.links.count == 1 && plain.links[0].host == "example.com",
              "an https link stays a link: \(plain)")
        let maps = rendered("[Open in Maps](https://maps.apple.com/?saddr=1,2)")
        check(maps.text == "Open in Maps" && !maps.links.isEmpty && maps.links.allSatisfy { $0.host == "maps.apple.com" },
              "the Maps directions link stays a link: \(maps)")
        let source = rendered("[1] [Quarterly results: what changed](http://news.example.org/a?b=1) — news.example.org")
        check(!source.links.isEmpty && source.links.allSatisfy { $0.scheme == "http" && $0.host == "news.example.org" }
                && source.text.contains("Quarterly results: what changed"),
              "a research source keeps its link: \(source)")
        let bold = rendered("[**Read** the guide](https://example.com/guide)")
        check(bold.text == "Read the guide" && !bold.links.isEmpty && bold.links.allSatisfy { $0.host == "example.com" },
              "a link with bold inside its label stays whole: \(bold)")

        // Anything that is not a web page loses its link and keeps its label.
        for (markdown, label) in [
            ("[Open the invoice](shortcuts://run-shortcut?name=a)", "Open the invoice"),
            ("[a](file:///tmp/x.command)", "a"),
            ("[a](tel:123)", "a"),
            ("[a](smb://h/s)", "a"),
            ("[a](mailto:someone@example.com)", "a"),
        ] {
            let out = rendered(markdown)
            check(out.links.isEmpty && out.text == label, "\(markdown) must be plain text: \(out)")
        }
        let autolink = rendered("Call <facetime:x@y.z> now")
        check(autolink.links.isEmpty && autolink.text.contains("facetime:x@y.z"), "an autolink is held to the same rule: \(autolink)")
        for destination in ["shortcuts://run-shortcut?name=a", "file:///tmp/x.command", "tel:123", "smb://h/s",
                            "mailto:someone@example.com", "facetime:x@y.z", "x-apple.systempreferences:com.apple.preference",
                            "ftp://files.example.com/a", "https:relative"] {
            let out = MarkdownLinks.safe(built("Open the invoice", destination))
            check(out.runs.allSatisfy { $0.link == nil } && String(out.characters) == "Open the invoice",
                  "a hand-built \(destination) link must be plain text")
        }
        let kept = MarkdownLinks.safe(built("Open the page", "HTTPS://Example.com/a"))
        check(kept.runs.contains { $0.link != nil }, "the scheme is matched whatever its case")
        check(MarkdownLinks.mayOpen(URL(string: "https://example.com/a")!) && MarkdownLinks.mayOpen(URL(string: "http://example.com")!),
              "http and https open")
        check(!MarkdownLinks.mayOpen(URL(string: "file:///tmp/x")!) && !MarkdownLinks.mayOpen(URL(string: "tel:123")!)
                && URL(string: "https:///nohost").map(MarkdownLinks.mayOpen) != true, "nothing else opens, nor a link with no host")

        // One refused link never costs its neighbours theirs, or any text.
        let mixed = rendered("Read [the guide](https://example.com/guide) or [run it](shortcuts://run-shortcut?name=a) now.")
        check(mixed.text == "Read the guide or run it now." && mixed.links.count == 1 && mixed.links[0].host == "example.com",
              "only the refused link is taken off: \(mixed)")

        // A label that reads as one site's address while the link opens another.
        let spoof = rendered("[https://accounts.google.com](https://evil.example/login)")
        check(spoof.links.allSatisfy { $0.host != "evil.example" } && spoof.text.contains("https://accounts.google.com"),
              "a label naming one site never opens another: \(spoof)")
        for (label, destination) in [
            ("accounts.example.com", "https://evil.example/login"),
            ("www.example.com", "https://evil.example/"),
            ("Sign in at https://accounts.example.com today", "https://evil.example/"),
            ("example.com", "https://example.com.evil.example/"),
            ("https://example.com@evil.example/", "https://evil.example/"),
            // Read as a browser reads it: hidden characters gone, look-alike dots as dots.
            ("bank.example\u{200B}", "https://evil.example/"),
            ("bank\u{200D}.example", "https://evil.example/"),
            ("\u{202E}bank.example\u{202C}", "https://evil.example/"),
            ("bank.example\u{FEFF}", "https://evil.example/"),
            ("bank\u{3002}example", "https://evil.example/"),
            ("bank\u{2024}example", "https://evil.example/"),
            ("bank\u{FF0E}example", "https://evil.example/"),
            ("bank\u{FF61}example", "https://evil.example/"),
            ("www\u{3002}bank\u{3002}example", "https://evil.example/"),
            // A domain anywhere in the label, not only a label that is one.
            ("Log in at bank.example now", "https://evil.example/"),
            ("Log in at bank\u{3002}example\u{200B} now", "https://evil.example/"),
            ("Example.com raises prices", "https://news.example.org/story"),
            ("Reset it on (bank.example).", "https://evil.example/"),
            // More dot look-alikes, and a dot-like mark no list names between Latin letters.
            ("bank\u{A4F8}example", "https://evil.example/"),
            ("bank\u{0701}example", "https://evil.example/"),
            ("bank\u{0660}example", "https://evil.example/"),
            ("bank\u{00B7}example", "https://evil.example/"),
            ("bank\u{06F0}example", "https://evil.example/"),
            ("bank\u{A60E}example", "https://evil.example/"),
            ("bank\u{2E31}example", "https://evil.example/"),
            ("Log in at bank\u{055D}example", "https://evil.example/"),
            // Near-invisible spaces read as nothing.
            ("bank.\u{200A}example", "https://evil.example/"),
            ("bank\u{2009}.example", "https://evil.example/"),
            ("bank.\u{202F}example", "https://evil.example/"),
            ("bank.\u{205F}example", "https://evil.example/"),
            ("Log in at bank\u{2008}.\u{2006}example now", "https://evil.example/"),
            // Bare IP addresses are hosts.
            ("192.0.2.1", "https://evil.example/"),
            ("Router at 192.0.2.1:8080", "https://evil.example/"),
            ("[2001:db8::1]", "https://evil.example/"),
            ("Open http://[2001:db8::1]:8080/admin", "https://evil.example/"),
            // Spacing, modifier and combining dots; full-width letters around a stop.
            ("bank\u{A78F}example", "https://evil.example/"),
            ("bank\u{02D9}example", "https://evil.example/"),
            ("bank\u{0307}example", "https://evil.example/"),
            ("bank\u{0323}example", "https://evil.example/"),
            ("bank\u{0358}example", "https://evil.example/"),
            ("\u{FF42}\u{FF41}\u{FF4E}\u{FF4B}\u{3002}\u{FF45}\u{FF58}\u{FF41}\u{FF4D}\u{FF50}\u{FF4C}\u{FF45}", "https://evil.example/"),
            ("bel\u{00B7}bank\u{00B7}example", "https://evil.example/"),
            // More IP forms.
            ("2001:db8::1", "https://evil.example/"),
            ("Admin at 2001:db8:0:0:0:0:0:1 now", "https://evil.example/"),
            ("Admin at 0xC0.0.2.1", "https://evil.example/"),
            ("Router 0xc0.0xa8.0.1:8080", "https://evil.example/"),
            ("3232235521", "https://evil.example/"),
            ("Release 1.2.3.4 notes", "https://evil.example/"),
        ] {
            let out = MarkdownLinks.safe(built(label, destination))
            check(out.runs.allSatisfy { $0.link == nil } && String(out.characters) == label,
                  "\(label) must not link to \(destination)")
        }
        // A host that hides a character never opens, whatever its label.
        for destination in [
            "https://bank.example%E2%80%8B/",
            "https://bank%E2%80%AE.example/",
            "https://bank.example%25E2%2580%258B/",
            "https://bank%00.example/",
            "https://bank.example%0A/",
            "https://bank.example%ZZ/",
        ] {
            let url = URL(string: destination)
            check(url.map(MarkdownLinks.mayOpen) != true, "a host hiding a character must not open: \(destination)")
            check(MarkdownLinks.safe(built("Open", destination)).runs.allSatisfy { $0.link == nil },
                  "a link to \(destination) must be plain text")
        }
        // Raw, the parser and Foundation drop the character (the link then really
        // opens the plain host) or refuse the address: never a hidden host either way.
        for markdown in ["[Open](https://bank.example\u{200B}/)", "[Open](https://bank\u{202E}elpmaxe.evil/)"] {
            let out = rendered(markdown)
            check(out.links.allSatisfy { MarkdownLinks.mayOpen($0) && !$0.absoluteString.unicodeScalars.contains(where: MarkdownLinks.isHidden) },
                  "\(markdown.debugDescription) opens nothing hidden: \(out)")
        }
        let zeroWidth = rendered("[bank.example](https://bank.example\u{200B}/)")
        check(zeroWidth.links.allSatisfy { $0.host == "bank.example" }, "a dropped zero-width space leaves the plain host: \(zeroWidth)")
        // Escapes in the destination: still the site the label names, or not a link.
        let at = rendered("[bank.example](https://evil.example\\@bank.example/)")
        check(!at.links.isEmpty && at.links.allSatisfy { $0.host == "bank.example" }, "an escaped @ goes to bank.example: \(at)")
        let dot = rendered("[bank.example](https://evil.example\\.bank.example/)")
        check(dot.links.allSatisfy { $0.host == "bank.example" || ($0.host ?? "").hasSuffix(".bank.example") },
              "an escaped dot never opens another site: \(dot)")
        // Links that touch, and text stuck to a link, read as one word on screen.
        for markdown in [
            "[bank](https://evil.example/a)[.example](https://evil.example/b)",
            "[bank](https://evil.example/a)[.example](https://bank.example/b)",
            "[ban](https://evil.example)k.example",
            "Log in at bank.[example](https://evil.example/)",
            "Log in at [bank](https://evil.example/a)\u{200A}[.example](https://evil.example/b) now",
            "[bank.](https://evil.example/)\u{200B}example",
        ] {
            let out = rendered(markdown)
            check(out.links.allSatisfy { $0.host == "bank.example" } && out.links.count <= 1 && out.text.contains("example"),
                  "\(markdown.debugDescription) must not open another site: \(out)")
        }
        let twoRuns: AttributedString = {
            var first = AttributedString("bank"); first.link = URL(string: "https://evil.example/a")
            var second = AttributedString(".example"); second.link = URL(string: "https://evil.example/b")
            return first + second
        }()
        check(MarkdownLinks.safe(twoRuns).runs.allSatisfy { $0.link == nil }, "hand-built touching links are judged together")
        // Neighbours with a space between stay apart, and matching pieces keep their links.
        let apart = rendered("Visit bank.example or [Open](https://evil.example/) the page.")
        check(apart.links.count == 1, "text across a space is not part of a label: \(apart)")
        let sameSite = rendered("[bank](https://bank.example/a)[.example](https://bank.example/b)")
        check(sameSite.links.count == 2, "touching links to the site shown keep their links: \(sameSite)")
        // Japanese and Chinese write no spaces and end sentences with 。: not a dot.
        for markdown in [
            "詳細は[こちら](https://news.example.jp/a)。ご確認ください。",
            "请看[这里](https://news.example.cn/a)。谢谢",
            "詳細は[こちら](https://news.example.jp/a)｡ご確認ください｡",
            "[Intel·ligència](https://news.example.org/ia) i més",
        ] {
            let out = rendered(markdown)
            check(out.links.count == 1, "\(markdown) keeps its link: \(out)")
        }
        // A stretch is judged in linear time: thousands of touching links stay quick.
        for (prefix, expectLinks) in [("", true), ("bank.example/", false)] {
            var many = AttributedString(prefix)
            for index in 0..<4000 {
                var piece = AttributedString(index % 2 == 0 ? "a" : "b")
                piece.link = URL(string: "https://site\(index).example/p")
                many.append(piece)
            }
            let started = Date()
            let out = MarkdownLinks.safe(many)
            let seconds = Date().timeIntervalSince(started)
            check(seconds < 2.0, "4000 touching links took \(seconds) s")
            check(out.runs.contains { $0.link != nil } == expectLinks, "4000 touching links after \(prefix.debugDescription) judged as one stretch")
        }
        let sentence = rendered("Read [the guide](https://example.com/guide), then [Open in Maps](https://maps.apple.com/?q=x).")
        check(sentence.links.count == 2, "ordinary links in a sentence stay links: \(sentence)")
        let split = rendered("[accounts.**example**.com](https://evil.example/login)")
        check(split.links.isEmpty && split.text.contains("example"), "bold inside the label does not hide the mismatch: \(split)")
        // The same site, a subdomain of it, a file name and ordinary words are all fine.
        for (label, destination) in [
            ("https://example.com/a", "https://example.com/b"),
            ("www.example.com", "https://example.com/a"),
            ("Example.com", "https://www.example.com/"),
            ("example.com", "https://maps.example.com/x"),
            ("http://localhost:3000", "http://localhost:3000/status"),
            ("README.md", "https://code.example.com/acme/tool/README.md"),
            ("Write to someone@example.com", "https://help.example.org/contact"),
            ("Version 2.1 notes, e.g. the fix", "https://example.org/notes"),
            ("Open in Maps", "https://maps.apple.com/?daddr=1+Example+St"),
            ("Harbor 0.2.2 release notes: what changed", "https://news.example.org/harbor"),
            ("See notes.md and report.pdf", "https://code.example.com/acme/tool"),
            ("Log in at bank.example now", "https://login.bank.example/"),
            ("bank\u{3002}example\u{200B}", "https://bank.example/"),
            ("Node.js and Vue.js guides", "https://docs.example.org/"),
            ("192.0.2.1", "http://192.0.2.1/admin"),
            ("http://[2001:db8::1]:8080", "http://[2001:db8::1]:8080/status"),
            ("[2001:db8::1]", "http://[2001:db8::1]/"),
            ("Version 2.1.3 notes", "https://example.org/notes"),
            ("ハリー・ポッター", "https://books.example.org/hp"),
            ("bank\u{A4F8}example", "https://bank.example/"),
            // Catalan, Polish, Japanese and numbers stay ordinary words.
            ("Intel\u{00B7}lig\u{00E8}ncia artificial", "https://news.example.org/ia"),
            ("Inte\u{0140}lig\u{00E8}ncia", "https://news.example.org/ia"),
            ("Col\u{00B7}legi d'Advocats", "https://col.example.org/"),
            ("COL\u{00B7}LEGI", "https://col.example.org/"),
            ("\u{017B}\u{00F3}\u{0142}wie", "https://pl.example.org/"),
            ("\u{8A73}\u{7D30}\u{3002}", "https://news.example.jp/a"),
            ("Release 1.2.3 notes", "https://example.org/notes"),
            ("Meet at 12:30:45", "https://cal.example.org/"),
            ("Top 2024 picks", "https://example.org/top"),
            ("Call 16777215", "https://example.org/call"),
            ("2001:db8::1", "http://[2001:db8::1]/"),
            ("10.0.0.1", "http://10.0.0.1/"),
        ] {
            let out = MarkdownLinks.safe(built(label, destination))
            check(out.runs.contains { $0.link != nil } && String(out.characters) == label,
                  "\(label) may link to \(destination)")
        }
    }

    /// A streaming answer hides only a bold marker still waiting for its pair.
    static func streamingBoldChecks() {
        let cases: [(String, String, String)] = [
            ("is **bold** here", "is **bold** here", "balanced markers stay"),
            ("is **Worksheet 3 for", "is Worksheet 3 for", "an open marker hides until its pair arrives"),
            ("is **", "is ", "a marker at the very end hides"),
            ("**a** and **b", "**a** and b", "only the unpaired marker hides"),
            ("```py\nf(**kw", "```py\nf(**kw", "a code fence is left alone"),
            ("call `f(**kw)` and **bold", "call `f(**kw)` and bold", "markers in inline code don't count"),
            ("call `f(**kw", "call `f(**kw", "an open inline code span keeps its asterisks"),
            ("2 ** 3 = 8", "2 ** 3 = 8", "asterisks between spaces stay"),
            ("2 ** 3 is **8", "2 ** 3 is 8", "a literal ** doesn't pair with a real marker"),
            ("a * b and *c", "a * b and *c", "single asterisks are never touched"),
            ("done** later", "done** later", "a marker with a space after it opens nothing"),
            ("", "", "empty text"),
        ]
        for (input, expected, what) in cases {
            let got = StreamingMarkdown.withoutOpenBold(input)
            check(got == expected, "streaming bold: \(what): \(input.debugDescription) -> \(got.debugDescription)")
        }
    }

    // MARK: - Streaming parse

    /// Byte-for-byte equality of two block lists, every field.
    static func identical(_ a: [MarkdownView.Block], _ b: [MarkdownView.Block]) -> Bool {
        func bytes(_ s: String) -> [UInt8] { Array(s.utf8) }
        guard a.count == b.count else { return false }
        for (x, y) in zip(a, b) {
            guard x.kind == y.kind, bytes(x.body) == bytes(y.body), bytes(x.codeLang) == bytes(y.codeLang),
                  bytes(x.lang) == bytes(y.lang),
                  x.tableRows.map({ $0.map(bytes) }) == y.tableRows.map({ $0.map(bytes) }),
                  x.listItems.map({ bytes($0.marker) }) == y.listItems.map({ bytes($0.marker) }),
                  x.listItems.map({ bytes($0.text) }) == y.listItems.map({ bytes($0.text) })
            else { return false }
        }
        return true
    }

    /// A fixed-seed generator, so a failure reproduces.
    struct SplitMix64: RandomNumberGenerator {
        var state: UInt64
        mutating func next() -> UInt64 {
            state &+= 0x9E37_79B9_7F4A_7C15
            var z = state
            z = (z ^ (z >> 30)) &* 0xBF58_476D_1CE4_E5B9
            z = (z ^ (z >> 27)) &* 0x94D0_49BB_1331_11EB
            return z ^ (z >> 31)
        }
    }

    static func scalarPrefix(_ scalars: [Unicode.Scalar], _ n: Int) -> String {
        var view = String.UnicodeScalarView()
        view.append(contentsOf: scalars[0..<n])
        return String(view)
    }

    /// Streams `doc` through the remembered-prefix parse and checks every step
    /// against a whole parse of the same text.
    static func streamCheck(_ doc: String, _ label: String, rng: inout SplitMix64, everyScalar: Bool = true) {
        let scalars = Array(doc.unicodeScalars)
        func step(_ text: String, _ how: String) {
            let got = MarkdownView.streamingBlocks(text)
            let want = parse(text)
            check(identical(got, want), "streamed parse equals a whole parse (\(label), \(how)): \(text.debugDescription)")
        }
        if everyScalar {
            for n in 0...scalars.count { step(scalarPrefix(scalars, n), "prefix \(n)") }
            // What a streamed answer actually shows: an unpaired ** dropped.
            for n in 0...scalars.count {
                step(StreamingMarkdown.withoutOpenBold(scalarPrefix(scalars, n)), "bold-trimmed prefix \(n)")
            }
        }
        var n = 0
        while n < scalars.count {
            n = min(scalars.count, n + Int.random(in: 1...48, using: &rng))
            step(scalarPrefix(scalars, n), "chunked to \(n)")
        }
    }

    static func streamingChecks() {
        var rng = SplitMix64(state: 0x5EED_2026_1205)
        let docs: [(String, String)] = [
            ("paragraphs", "First paragraph line.\nSecond line.\n\nAnother paragraph.\n\n\nAnd a third."),
            ("list then paragraph", "Intro.\n\n- one\n- two\n\nAfter the list.\n\n- three\n\nEnd."),
            ("numbered lists", "Steps:\n\n1. first\n2) second\n10. tenth\n\nThen:\n\n3. again\n\nDone."),
            ("lists across blank lines", "- a\n\n- b\n\n\n- c\n  \n\t\n- d\nplain\n\n- e"),
            ("tables", "Before\n\n| Task | Time |\n| --- | --- |\n| Review | 10:00 |\n| Lunch | 12:00 |\n\nAfter\n\n| x | y |\n|---|---|\n| 1 | 2 |"),
            ("table still being written", "Text\n\n| A | B |\n| -- | --- |\n| partial"),
            ("invalid tables", "| only | one |\n\n| a | b |\n| c | d |\n\n- item\n\n| x |\n| --x |\n\nend"),
            ("fences", "Code:\n\n```swift\nlet a = 1\n\n\nlet b = 2\n```\n\nText ``` inline fence\n\n```\nno lang\n```\n```python\nopen fence\n\n- not a list"),
            ("four backticks", "a````b\n\n- x\n\n````\ncode````\n\nz``"),
            ("display math", "So:\n\n$$\nE = mc^2\n$$\n\n- item $x$\n\n$$a = b\n\n- next\n\n\\[x^2\n\n- after"),
            ("inline math and prices", "- costs $5\n\nIt is $5 and $x^2$ later\n\n- \\(\\beta\\) term\n\nPaid \\$5\n\n- done"),
            ("backslash before a blank line", "- a\\\n\n- b $$x\\\n\ny$$\n\n- c\n\n\\\n\n- d"),
            ("inline code across blank lines", "- a\n\n`code starts\n\n- b\n\nends` here\n\n- c\n\n``x\n\n- y``\n\n- z\n\n`never closed\n\n- w"),
            // Inside inline code nothing converts, so a span that closes later
            // must keep the exponents after a blank line as written.
            ("inline code holding exponents", "- a\n\n`x^2\n\n- b y^2\n\n| t^2 | u |\n|---|---|\n\n- c` x^2\n\n- d z^2"),
            ("double-tick code over a list", "- a\n\n``open\n\n- n^2\n\n- m^3``\n\n- k^2\n\n`one\n\n- q^2"),
            ("code and math together", "- `$x$` and $y$\n\n- `a`\n\n$b$ `c`\n\n- d\n\n- e"),
            ("br tags", "- line<br>break\n\n| a<br/>b | c |\n|---|---|\n| d | e<BR>f |\n\npara<br>two"),
            ("blank-line runs", "\n\n\n- a\n\n\n\n\n- b\n\n\n\npara\n\n\n\n- c\n\n\n"),
            ("crlf", "Intro\r\n\r\n- a\r\n- b\r\n\r\nText\r\n\r\n| a | b |\r\n|---|---|\r\n\r\n- c"),
            ("emoji and combining", "- caf\u{65}\u{301}\n\n\u{301}combining after a cut\n\n- 👩‍👩‍👧 family\n\n🇫🇷🇩🇪\n\n- e\u{301}\n\n```\u{301}\ncode\n```\u{301}after\n\n- z\u{200D}\n\n\u{0600}- prepend"),
            ("bold", "**Note** start\n\n- **open bold\n\n- closed** now\n\n2 ** 3 is **8\n\n- end"),
            ("superscripts", "- x^2\n\n^2. odd\n\n- 3^-2\n\nx^{12}\n\n1. a^n\n\n- done"),
        ]
        for (label, doc) in docs {
            MarkdownView.resetStreamingMemo()
            streamCheck(doc, label, rng: &rng)
        }
        // The same documents again without a reset, so cuts from one text are
        // offered to the next.
        for (label, doc) in docs { streamCheck(doc, label + " (shared memo)", rng: &rng, everyScalar: false) }

        // Random documents built from the pieces the parser cares about.
        let pieces = ["\n", "\n", "\n\n", "\n\n", "\n\n\n", "  \n", "\t\n", "- ", "- ", "* ", "• ", "1. ", "2) ",
                      "| a | b |", "|---|---|", "| 1 | 2 |", "|", "```", "```swift\n", "`", "``", "$", "$$", "$5",
                      "\\", "\\[", "\\]", "\\(", "\\)", "x^2", "^", "{", "}", "=", "**", "<br>", "word", "Some text",
                      " ", "\t", "é", "e\u{301}", "\u{301}", "👩‍👩‍👧", "🇫🇷", "\r\n", "\r", "\\frac{a}{b}", "β",
                      "\u{0600}", "\u{200D}", "item"]
        for doc in 0..<220 {
            var text = ""
            for _ in 0..<Int.random(in: 8...60, using: &rng) { text += pieces.randomElement(using: &rng)! }
            if doc % 4 == 0 { MarkdownView.resetStreamingMemo() }
            streamCheck(text, "random document \(doc)", rng: &rng, everyScalar: doc % 2 == 0)
        }

        // The remembered cut is really used: a long answer reuses most of itself.
        MarkdownView.resetStreamingMemo()
        let answer = longAnswer()
        var shown = ""
        for ch in answer {
            shown.append(ch)
            if shown.count % 40 == 0 { _ = MarkdownView.streamingBlocks(shown) }
        }
        let reused = MarkdownView.streamingReusableBytes(answer)
        check(reused > answer.utf8.count / 2, "a long streamed answer reuses its stable prefix (\(reused) of \(answer.utf8.count) bytes)")
        check(identical(MarkdownView.streamingBlocks(answer), parse(answer)), "the finished long answer parses the same")
    }

    /// An invented answer of about 12,000 characters: paragraphs, lists, tables
    /// and two code blocks.
    static func longAnswer() -> String {
        var out = "Here is a plan for the week, with the details for each part below.\n\n"
        var section = 0
        while out.count < 11_600 {
            section += 1
            out += "Part \(section) covers the main idea in a few sentences. It explains why the step matters, "
                + "what to prepare beforehand and how long it usually takes, so the reader can plan around it.\n"
                + "A second line keeps the same paragraph going with a little more detail about the order.\n\n"
            out += (1...4).map { "- Point \($0) of part \(section): keep the notes short and check them twice" }
                .joined(separator: "\n") + "\n\n"
            if section % 3 == 0 {
                out += "| Step | Time | Owner |\n| --- | --- | --- |\n"
                out += (1...4).map { "| Item \($0) | \($0 * 15) min | Team \(section) |" }.joined(separator: "\n") + "\n\n"
            }
            if section == 4 {
                out += "```python\ndef total(values):\n    result = 0\n    for v in values:\n        result += v\n    return result\n```\n\n"
            }
            if section == 9 {
                out += "```\nstep one\nstep two\n\nstep three\n```\n\n"
            }
            out += "1. Review part \(section)\n2. Share it\n\n"
        }
        return out + "That is everything for this week."
    }

    /// `--timing`: an answer streamed in 40-character appends, parsed whole on
    /// every flush and through the remembered prefix. Never launches anything.
    static func timing() {
        let answer = longAnswer()
        var flushes: [String] = []
        var shown = ""
        for ch in answer {
            shown.append(ch)
            if shown.count % 40 == 0 { flushes.append(shown) }
        }
        flushes.append(answer)
        func run(_ name: String, _ parse: (String) -> [MarkdownView.Block]) {
            var total: UInt64 = 0, worst: UInt64 = 0
            for text in flushes {
                let t0 = DispatchTime.now().uptimeNanoseconds
                let blocks = parse(text)
                let dt = DispatchTime.now().uptimeNanoseconds - t0
                total += dt
                worst = max(worst, dt)
                if blocks.isEmpty { print("unexpected empty parse") }
            }
            print(String(format: "%@: %d flushes, total %.1f ms, slowest %.3f ms, mean %.3f ms", name, flushes.count,
                         Double(total) / 1e6, Double(worst) / 1e6, Double(total) / 1e6 / Double(flushes.count)))
        }
        print("answer: \(answer.count) characters, \(parse(answer).count) blocks")
        for round in 1...3 {
            print("round \(round)")
            run("  whole parse every flush ") { MarkdownView(text: $0).blocks() }
            MarkdownView.resetStreamingMemo()
            run("  remembered stable prefix") { MarkdownView.streamingBlocks($0) }
        }
        var mismatches = 0
        MarkdownView.resetStreamingMemo()
        for text in flushes where !identical(MarkdownView.streamingBlocks(text), parse(text)) { mismatches += 1 }
        print("mismatches: \(mismatches)")
    }

    static func main() {
        if CommandLine.arguments.contains("--timing") {
            timing()
            return
        }
        streamingChecks()
        linkChecks()
        mathChecks()
        solitaryPipeAndOrderingChecks()
        tableValidationChecks()
        growingPrefixChecks()
        existingMarkdownChecks()
        streamingBoldChecks()
        headingChecks()
        print("Markdown contract passed (\(assertions) assertions)")
    }

    /// "# Title" is a heading, never a literal "#" line (Ideate and Ask both use MarkdownView).
    static func headingChecks() {
        let doc = parse("# Trip plan\nPack light.\n\n## Day one ##\n- Museum\n- Dinner\n### Notes\nBring a charger.")
        check(kindNames(doc) == ["heading", "paragraph", "heading", "list", "heading", "paragraph"], "headings split the prose: \(kindNames(doc))")
        let heads = doc.filter { if case .heading = $0.kind { return true }; return false }
        check(heads.map(\.body) == ["Trip plan", "Day one", "Notes"], "the title without its #s, closing ones too: \(heads.map(\.body))")
        check(heads.map(\.level) == [1, 2, 3], "levels 1 to 3")
        check(!visibleText(doc).contains("#"), "no literal # is shown")
        check(kindNames(parse("#hashtag and #another")) == ["paragraph"], "a hashtag is not a heading")
        check(kindNames(parse("#")) == ["paragraph"] && kindNames(parse("# ")) == ["paragraph"], "a bare # stays text")
        check(kindNames(parse("Issue #12 is fixed")) == ["paragraph"], "a # inside a line is text")
        check(kindNames(parse("```\n# a comment\n```")) == ["code"], "a # inside code stays code")
        check(parse("####### seven").first?.kind == .paragraph, "seven #s is not a heading")
        check(MarkdownView.headingStep(1) > MarkdownView.headingStep(2) && MarkdownView.headingStep(2) > MarkdownView.headingStep(3)
                && MarkdownView.headingStep(3) == MarkdownView.headingStep(6) && MarkdownView.headingStep(3) > 0,
              "three sizes, each larger than body text")
        // A reply that streams in parses the same as the finished text at every length.
        let answer = "# Plan\n\nFirst part.\n\n- one\n- two\n\n## Next\n\nSecond part with `code`.\n\n1. a\n2. b\n\n### Last\nDone."
        MarkdownView.resetStreamingMemo()
        var shown = "", mismatches = 0
        for ch in answer {
            shown.append(ch)
            if !identical(MarkdownView.streamingBlocks(shown), parse(shown)) { mismatches += 1 }
        }
        check(mismatches == 0, "streaming with headings matches a whole parse at every length (\(mismatches) mismatches)")
    }
}
