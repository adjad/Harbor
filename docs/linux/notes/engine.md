# Engine: notes for the changelog and the privacy text

## Changelog

- Harbor chooses a model and the processor or graphics card to run it on. You can change either.
- It tests each graphics card for right answers before relying on it, and uses the processor when a card
  fails. It tests again when the driver changes.
- Models download in the background, carry on after a lost connection, and are checked before use.
- The model loads when you ask something and leaves memory when it isn't used for a while.
- Harbor loads a model only when there is enough free memory for it. If there isn't, it says how much it needs
  instead of slowing the computer down, or uses the smaller model if that one fits.
- Looking at a picture needs over 1 GB more than text does. On a computer with 8 GB of memory Harbor will often say
  there isn't room for it, and text questions go on working.
- You can delete a model while it downloads, and start a stopped download again at once.
- In a terminal, `harbor ask` and `harbor chat` ask before they download a model. In a script they download nothing
  and say what to run.
- Harbor starts without a model, so setup can download one. Where no model fits, it offers a cloud provider.
- On a computer with a suitable NVIDIA card, setup offers an optional engine made for it (824 MB to download). Only
  the model server, its libraries and their licences are kept from that download.

## Privacy

- Stored on this computer, in Harbor's data folder: the model and device you chose, each device's test result and
  speed, the graphics driver's version, and the engine's log. Models are in the models folder.
- Leaves this computer: only download requests, when you download a model or the NVIDIA engine. They go to
  huggingface.co and github.com and the hosts those two redirect to. They carry no account and nothing about
  you beyond what any download shows, such as your internet address.
- If the engine crashes, no core file with your conversation in it is written.
- Questions to a local model go to a program on this computer over a private socket, not over the network.
