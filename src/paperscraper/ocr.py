"""Read the text of scanned pages with the Mac's built-in text recognition (Apple Vision).

Runs on the machine, with no download, service or separate install. On other systems `available()`
is False and scanned pages stay flagged as having no text.
"""

from __future__ import annotations

import sys

from . import settings

DPI = 200  # enough for body text; higher is slower for no gain on typed documents


def available() -> bool:
    if settings.OCR == "off" or sys.platform != "darwin":
        return False
    try:
        import Vision  # noqa: F401
    except ImportError:
        return False
    return True


def read_image(png: bytes, fast: bool | None = None) -> str:
    """Text found in one page image, in reading order."""
    import Vision
    from Foundation import NSData

    fast = settings.OCR == "fast" if fast is None else fast
    request = Vision.VNRecognizeTextRequest.alloc().init()
    request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelFast if fast else Vision.VNRequestTextRecognitionLevelAccurate)
    request.setRecognitionLanguages_(["en-GB", "en-US"])
    request.setUsesLanguageCorrection_(not fast)
    handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(NSData.dataWithBytes_length_(png, len(png)), None)
    ok, _error = handler.performRequests_error_([request], None)
    if not ok:
        return ""
    lines = []
    for obs in request.results() or []:
        best = obs.topCandidates_(1)
        if best:
            box = obs.boundingBox()  # origin bottom-left, fractions of the page
            lines.append((round(1 - box.origin.y - box.size.height, 2), box.origin.x, str(best[0].string())))
    lines.sort()
    return "\n".join(text for _, _, text in lines)


def read_page(page, fast: bool | None = None) -> str:
    """Recognise the text of one PyMuPDF page."""
    pix = page.get_pixmap(dpi=DPI, alpha=False)
    return read_image(pix.tobytes("png"), fast)
