"""Can this file really be opened? Decoding a file from outside is risky, so it happens in a separate process with
no access to our settings, and with limits on memory, time and size.

This file is also that process: it reads the file from standard input and exits with 0 when it opens."""
import subprocess
import sys

SECONDS = 20  # of processor time
PATIENCE = 60  # seconds of waiting: longer means that this computer is too busy, not that the file is bad
MEMORY = 2 * 1024**3
MAX_PIXELS = 100_000_000
MAX_PAGES = 50
READY = b"ready"


def opens(data: bytes, media_type: str) -> bool:
    """TimeoutError: this computer is too busy to tell. RuntimeError: the check itself does not work here."""
    try:
        done = subprocess.run([sys.executable, "-I", __file__, media_type], input=data, env={"OPENBLAS_NUM_THREADS": "1"},
                              timeout=PATIENCE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False)
    except subprocess.TimeoutExpired as e:
        raise TimeoutError from e
    if done.stdout != READY:  # it failed before it looked at the file, so this says nothing about the file
        raise RuntimeError(f"the file check could not start: {done.returncode}")
    return done.returncode == 0


def _open_pdf(data: bytes) -> bool:
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(data)
    if not 1 <= len(pdf) <= MAX_PAGES:
        return False
    page = pdf[0]
    page.render(scale=min(1.0, 600 / max(*page.get_size(), 1.0)))
    return True


def _open_picture(data: bytes) -> bool:
    import cv2
    import numpy as np

    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_REDUCED_GRAYSCALE_8) is not None


def _main() -> int:
    import os
    import resource

    os.environ["OPENCV_IO_MAX_IMAGE_PIXELS"] = str(MAX_PIXELS)  # checked from the header, before decoding
    import cv2
    import numpy  # noqa: F401 - loaded now, so that trouble with it is not blamed on the file
    import pypdfium2  # noqa: F401

    cv2.setNumThreads(1)
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    resource.setrlimit(resource.RLIMIT_CPU, (SECONDS, SECONDS))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))  # it never writes a file
    os.write(1, READY)
    data = sys.stdin.buffer.read()
    return 0 if (_open_pdf if sys.argv[1] == "application/pdf" else _open_picture)(data) else 1


if __name__ == "__main__":
    sys.exit(_main())
