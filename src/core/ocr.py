import logging
from pathlib import Path

import onnxruntime as ort
import rapidocr_onnxruntime
from rapidocr_onnxruntime import RapidOCR
import yaml


def create_ocr(**options) -> RapidOCR:
    config_path = Path(rapidocr_onnxruntime.__file__).with_name('config.yaml')
    config = yaml.safe_load(config_path.read_text(encoding='utf-8'))
    enabled = [stage for stage in ('Det', 'Cls', 'Rec') if config[stage]['use_cuda']]
    if enabled:
        if 'CUDAExecutionProvider' not in ort.get_available_providers():
            raise RuntimeError('OCR 已配置 CUDA，但当前 ONNX Runtime 未提供 CUDAExecutionProvider')
        ort.preload_dlls(directory='')
    engine = RapidOCR(**options)
    if enabled:
        sessions = {'Det': engine.text_detector.infer.session, 'Cls': engine.text_cls.infer.session,
                    'Rec': engine.text_recognizer.session.session}
        for stage in enabled:
            providers = sessions[stage].get_providers()
            if providers[0] != 'CUDAExecutionProvider':
                raise RuntimeError(f'OCR {stage} 未能启用 CUDA，实际后端为 {providers}')
        logging.getLogger(__name__).info('OCR 已启用 CUDAExecutionProvider (%s)', ', '.join(enabled))
    return engine
