"""Batch OCR for known inventory text regions in captured game screenshots."""

from collections.abc import Iterable, Iterator
from itertools import islice

import numpy as np

from src.strategy.screen_detector import ScreenDetector


def recognize_inventory_regions(
    regions: Iterable[np.ndarray], *, batch_size: int = 36
) -> Iterator[tuple[str, float]]:
    """Read cropped BGR images in input order without rerunning text detection."""
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    recognize = ScreenDetector.get_ocr().text_recognizer
    source = iter(regions)
    while batch := list(islice(source, batch_size)):
        if any(image.ndim != 3 or image.size == 0 or image.shape[2] != 3 for image in batch):
            raise ValueError("expected non-empty BGR inventory regions")
        results, _ = recognize(batch)
        if len(results) != len(batch):
            raise RuntimeError(f"expected {len(batch)} OCR results, received {len(results)}")
        for text, confidence in results:
            yield text, float(confidence)
