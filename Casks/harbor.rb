# Homebrew Cask for Harbor, the notarized Mac app ZIP from GitHub Releases.
#
# This checked-in copy is the template: build-support/homebrew_cask.py fills the
# three placeholders from the release ZIP, and the signed release job keeps the
# filled copy with its receipts. A maintainer commits that copy here after a
# notarized release (docs/install-homebrew.md). Until then `brew install` refuses
# this file, because its checksum placeholder is not a checksum.
cask "harbor" do
  version "__VERSION__,__BUILD__"
  sha256 "__SHA256__"

  url "https://github.com/adjad/Harbor/releases/download/v#{version.csv.first}/01-Harbor-#{version.csv.first}-#{version.csv.second}-arm64.zip"
  name "Harbor"
  desc "Private assistant that runs on your Mac"
  homepage "https://github.com/adjad/Harbor"

  depends_on arch: :arm64
  depends_on macos: ">= :sonoma"

  app "Harbor.app"

  uninstall quit: "com.harbor.assistant"

  # Harbor's own app folders only. ~/.moe (chats, memory, mail copies) is left for
  # Harbor's Reset (/resetharbor) or for you to remove by hand.
  zap trash: [
    "~/Library/Application Support/Harbor",
    "~/Library/Caches/com.harbor.assistant",
    "~/Library/HTTPStorages/com.harbor.assistant",
    "~/Library/Preferences/com.harbor.assistant.plist",
    "~/Library/Saved Application State/com.harbor.assistant.savedState",
  ]
end
