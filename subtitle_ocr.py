"""本地 PP-OCR 文本检测与单行识别。模型来自 rapidocr-onnxruntime。"""
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path
import unicodedata

import cv2
import numpy as np


@lru_cache(maxsize=1)
def _models():
    import onnxruntime as ort
    root = Path(find_spec("rapidocr_onnxruntime").origin).parent / "models"
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2

    def session(kind):
        path = root / f"ch_PP-OCRv3_{kind}_infer.onnx"
        return ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])

    det, rec = session("det"), session("rec")
    alphabet = rec.get_modelmeta().custom_metadata_map["character"].splitlines()
    return det, rec, ["", *alphabet, " "]


def _boxes(image, det):
    """检测器输出文字核心区域，坐标换回原字幕条。"""
    h, w = image.shape[:2]
    scale = min(1, 1152 / w)
    size = tuple(max(32, round(v * scale / 32) * 32) for v in (w, h))
    pixels = cv2.resize(image, size).astype(np.float32) / 255
    pixels -= np.array([.485, .456, .406], np.float32)
    pixels /= np.array([.229, .224, .225], np.float32)
    heat = det.run(None, {det.get_inputs()[0].name: pixels.transpose(2, 0, 1)[None]})[0][0, 0]
    stats = cv2.connectedComponentsWithStats((heat > .3).astype(np.uint8))[2]
    for x, y, width, height, _ in stats[1:]:
        if height >= 4 and width >= .7 * height:
            yield (x*w/size[0], y*h/size[1], width*w/size[0], height*h/size[1])


def _recognize(image, rec, keys):
    width = max(16, min(4096, round(image.shape[1] * 48 / image.shape[0])))
    pixels = cv2.resize(image, (width, 48)).astype(np.float32) / 127.5 - 1
    scores = rec.run(None, {rec.get_inputs()[0].name: pixels.transpose(2, 0, 1)[None]})[0][0]
    # CTC 解码：只消除连续重复标签，空标签隔开的重字必须保留。
    ids = scores.argmax(1)
    valid = (ids != 0) & (ids != np.r_[-1, ids[:-1]])
    if not valid.any():
        return "", 0.
    text = "".join(keys[i] for i in ids[valid])
    return text, float(scores.max(1)[valid].mean())


def text_key(text):
    text = "".join(unicodedata.normalize("NFC", text).split())
    return text.strip("‘’“”\"'!！") or text


def read_caption(strip, top, bottom):
    """只读中心落在字幕带内的主文字行和对齐的第二行。"""
    det, rec, keys = _models()
    boxes = [b for b in _boxes(strip, det) if top <= b[1]+b[3]/2 < bottom]
    if not boxes:
        return "", 0.
    center = strip.shape[1] / 2
    def rank(box):
        x, _, w, h = box
        return w*h / (1 + abs(x+w/2-center)/center)

    main = max(boxes, key=rank)
    lines = []
    while boxes and len(lines) < 2:
        x, y, w, h = max(boxes, key=rank)
        cy = y+h/2
        row = [b for b in boxes if abs(b[1]+b[3]/2-cy) <= h*.55]
        boxes = [b for b in boxes if b not in row]
        # 同行文字可能被空格分开，合并相邻框，排除远处按钮和角标。
        left, right = x, x+w
        for bx, _, bw, bh in sorted(row, key=lambda b: abs(b[0]+b[2]/2-(x+w/2))):
            # 核心框通常只有实际字高的一半，给两字宽的空格留余量。
            if bh >= .65*h and bx <= right+4*h and bx+bw >= left-4*h:
                left, right = min(left, bx), max(right, bx+bw)
        if lines and (h < main[3]*.72 or abs((left+right)/2-center) > .25*center):
            continue
        pad = .8*h
        crop = strip[max(0, round(y-pad)):round(y+h+pad),
                     max(0, round(left-pad)):round(right+pad)]
        text, score = _recognize(crop, rec, keys)
        if score >= .5 and text_key(text):
            lines.append((cy, text, score))
    if not lines:
        return "", 0.
    return text_key("".join(t for _, t, _ in sorted(lines))), min(s for _, _, s in lines)
