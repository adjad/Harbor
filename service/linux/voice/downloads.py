"""Voice's entries on the "Voice and extras" page (service/setup/extras.py)."""
from __future__ import annotations

from service.linux.voice import models, ocr, packs

# What the licence of the European model asks for (CC-BY-4.0), where it is offered.
_CREDIT = (" The model is Parakeet TDT 0.6B v3 by NVIDIA, made smaller by others, under the CC BY 4.0 licence: "
           "huggingface.co/nvidia/parakeet-tdt-0.6b-v3, creativecommons.org/licenses/by/4.0.")


def register() -> None:
    try:
        from service.setup.extras import Extra, Status, register as add
    except ModuleNotFoundError:         # the page that lists them comes with the pages part
        return

    def entry(extra_id: str, title: str, detail: str, order: int, download: packs.Download) -> None:
        def status() -> Status:
            return Status(download.state, download.progress, download.problem)
        add(Extra(id=extra_id, title=title, detail=detail, order=order, status=status, get=download.get,
                  stop=download.stop, remove=download.remove,
                  size_mb=lambda: round(download.pack.size / 1_000_000)))
    entry("speech", "Ask by voice and meeting notes",
          "Turns what is said into words on this computer, in its own language where Harbor has a model for it."
          + (_CREDIT if models.ears_pack() is models.EUROPEAN else ""), 10, models.EARS_DOWNLOAD)
    entry("voices", "Natural voices",
          "Six English voices for reading answers aloud. Without them Harbor uses the system voice.", 20,
          models.MOUTH_DOWNLOAD)
    entry("ocr", "Read text in pictures",
          "Lets Harbor read scans and photos of text, in English and this computer's language.", 30, ocr.DOWNLOAD)
