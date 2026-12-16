"""Text in pictures and scans, with Tesseract, inside the document reader's jail.

`recognize` is the Linux stand-in for mail_memory.bridge.recognize_text, with the same
limits and the same error codes. The picture must be a JPEG Harbor's own child re-encoded
from decoded pixels. The child (service/attachment_child.py, job `ocr`) runs the
distribution's own `tesseract` program and may read only the language files downloaded here.
Harbor doesn't carry Tesseract: the ready-made Python package brings JBIG-KIT, which is GPL.
"""
from __future__ import annotations

import locale
import math

from service import paths
from service.linux.voice import packs

MAX_BYTES = 6 * 1024 * 1024
MAX_CHARS = 100_000
MAX_SIDE, MAX_PIXELS = 8192, 40_000_000          # as the Mac app's reader
NEEDS_DATA = "To read text in pictures, download text reading in Settings."

# tessdata_fast (Apache-2.0) at one commit: language -> size and SHA-256.
_COMMIT = "87416418657359cb625c412a48b6e1d6d41c29bd"
LANGUAGES = {
    "eng": (4113088, "7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2"),
    "spa": (2294433, "6f2e04d02774a18f01bed44b1111f2cd7f3ba7ac9dc4373cd3f898a40ea6b464"),
    "fra": (1130365, "ced037562e8c80c13122dece28dd477d399af80911a28791a66a63ac1e3445ca"),
    "deu": (1525436, "19d219bbb6672c869d20a9636c6816a81eb9a71796cb93ebe0cb1530e2cdb22d"),
    "ita": (2701314, "b8f89e1e785118dac4d51ae042c029a64edb5c3ee42ef73027a6d412748d8827"),
    "por": (1982756, "c4932b937207a9514b7514d518b931a99938c02a28a5a5a553f8599ed58b7deb"),
    "nld": (6050296, "ced0e5e046a84c908a6aa7accbef9a232c4a5d9a8276691b81c6ee64d02963f6"),
    "pol": (4765518, "c4476cdbc0e33d898d32345122b7be1cbf85ace15f920f06c7714756e1ef79b2"),
    "rus": (3861738, "e16e5e036cce1d9ec2b00063cf8b54472625b9e14d893a169e2b0dedeb4df225"),
    "ukr": (3825102, "d59e53e2bded32f4445f124b4b00240fcac7e8044c003ab822ccb94f0b3db59b"),
    "tur": (4550554, "7393381111e1152420fc4092cb44eef4237580d21b92bf30d7d221aad192c6b7"),
    "vie": (531275, "79df64caf7bcfb2a27df5042ecb6121e196eada34da774956995747636d5bfa1"),
    "ind": (1122661, "69786901da87ab8766c1ea7fbb10b28f2110c14da3f6c8f2735df131fba95d88"),
    "ces": (3795684, "934bcaf97ef3348413263331131c9fa7f55f30db333c711929c124fb635f7e1b"),
    "swe": (4167034, "f7304988d41f833efebcc2d529df54b1903ecebbc3da1faabd19a0fddd4fe586"),
    "dan": (2580059, "acb1fd074487a31d1294fcdfd7d7c673467ffd8aeacb2ccd61ebcbf04eb4e2fa"),
    "nor": (3610079, "0451eb4f8049ae78196806bf878a389a2f40f1386fe038568cf4441226ba6ef2"),
    "fin": (7865732, "61a04cd62b507c3d9ae0e1cda399e6715ebf49dea9df47897c8acdcd3bd3e13c"),
    "ell": (1419514, "4fba8a0b461038d51f1c20d043d4f2ac38c4e778f1b90830847f7bd8fa3ba726"),
    "heb": (961404, "11f9e43ab227f786352a50f75c94c2e9906f1baba86d93276da19da7ce0904db"),
    "ara": (1432056, "e3206d3dc87fd50c24a0fb9f01838615911d25168f4e64415244b67d2bb3e729"),
    "hin": (1122751, "4c73ffc59d497c186b19d1e90f5d721d678ea6b2e277b719bee4e2af12271825"),
    "jpn": (2471260, "1f5de9236d2e85f5fdf4b3c500f2d4926f8d9449f28f5394472d9e8d83b91b4d"),
    "kor": (1677415, "6b85e11d9bbf07863b97b3523b1b112844c43e713df8b66418a081fd1060b3b2"),
    "chi_sim": (2469156, "a5fcb6f0db1e1d6d8522f39db4e848f05984669172e584e8d76b6b3141e1f730"),
    "chi_tra": (2366642, "529c5b5797d64b126065cd55f2bb4c7fd7b15790798091b1ff259941a829330b"),
}
# A computer's language to Tesseract's name for it.
_CODES = {"en": "eng", "es": "spa", "fr": "fra", "de": "deu", "it": "ita", "pt": "por", "nl": "nld", "pl": "pol",
          "ru": "rus", "uk": "ukr", "tr": "tur", "vi": "vie", "id": "ind", "cs": "ces", "sv": "swe", "da": "dan",
          "nb": "nor", "nn": "nor", "no": "nor", "fi": "fin", "el": "ell", "he": "heb", "ar": "ara", "hi": "hin",
          "ja": "jpn", "ko": "kor", "zh": "chi_sim", "zh_tw": "chi_tra", "zh_hk": "chi_tra"}


class OcrError(Exception):
    """`str()` is one of bridge.recognize_text's codes: bad_image, too_large, recognize_timeout,
    recognize_failed; or not_downloaded, not_installed, or recognize_busy: the time ran out on a
    picture that had to wait for another document, which says nothing about how fast this is."""


def own_language() -> str:
    """This computer's language as Tesseract names it, or "" for one not offered."""
    name = (locale.getlocale()[0] or "").lower()
    return _CODES.get(name) or _CODES.get(name.split("_")[0], "")


def pack() -> packs.Pack:
    """English, and this computer's own language."""
    wanted = dict.fromkeys(["eng", *filter(None, [own_language()])])
    return packs.Pack("ocr", tuple(packs.File(
        f"{code}.traineddata", *LANGUAGES[code],
        f"https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/{_COMMIT}/{code}.traineddata")
        for code in wanted), shared_folder=True)


def _changed() -> None:
    from service import hostplatform
    if hostplatform.IS_LINUX:
        from service.linux import capabilities
        capabilities.changed("voice")


DOWNLOAD = packs.Download(pack, changed=_changed)


def installed() -> bool:
    from service.linux.voice import readers
    return readers._program("tesseract") is not None


def ready() -> bool:
    return installed() and pack().ready


def languages() -> str:
    """The downloaded languages as Tesseract takes them: "eng+deu". "" for none."""
    folder = paths.moe_dir() / "models" / "ocr"
    present = [code for code in LANGUAGES if (folder / f"{code}.traineddata").is_file()]
    return "+".join(present[:4])


async def recognize(jpeg: bytes, timeout: float = 20.0) -> tuple[str, float]:
    """(text, confidence 0 to 1), ("", 0.0) when there is no text. Raises OcrError."""
    if not isinstance(jpeg, (bytes, bytearray)) or bytes(jpeg[:3]) != b"\xff\xd8\xff":
        raise OcrError("bad_image")
    if len(jpeg) > MAX_BYTES:
        raise OcrError("too_large")
    if not installed():
        raise OcrError("not_installed")
    chosen = languages()
    if not chosen:
        raise OcrError("not_downloaded")
    from service import documents
    waiting = documents._ONE_AT_A_TIME.locked()     # another document is being read first
    try:
        result = await documents.run_attachment_child("ocr", chosen, bytes(jpeg),
                                                      timeout=timeout if math.isfinite(timeout) else 60.0)
    except ValueError as error:             # run_child's one kind of failure, a sentence
        if str(error) != documents.TOO_SLOW:
            raise OcrError("recognize_failed") from None
        raise OcrError("recognize_busy" if waiting else "recognize_timeout") from None
    text, confidence = result.get("text"), result.get("confidence")
    if not isinstance(text, str) or type(confidence) not in (int, float) or not math.isfinite(confidence):
        raise OcrError("recognize_failed")
    return (text[:MAX_CHARS], min(1.0, max(0.0, float(confidence)))) if text.strip() else ("", 0.0)
