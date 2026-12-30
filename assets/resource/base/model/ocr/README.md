# PaddleOCR model

2026/06/12

from <https://www.paddleocr.ai/main/version3.x/algorithm/PP-OCRv6/PP-OCRv6.html>

## det model (`det.onnx`)

本地文件：`det.onnx`（PP-OCRv6_small_det），PP-OCRv6 的 small 档文本检测模型，面向移动端/桌面端的速度与精度平衡场景。

<https://paddle-model-ecology.bj.bcebos.com/paddlex/official_inference_model/paddle3.0.0/PP-OCRv6_small_det_onnx_infer.tar>

## rec model (`rec.onnx`)

本地文件：`rec.onnx`（PP-OCRv6_small_rec；同时供 `extensions/hif/battle_engine/models.py` 与 `battle_recognition.py` 直接加载），PP-OCRv6 的 small 档文本识别模型，支持简体中文、繁体中文、英文、日文及 46 种拉丁语系语言。

<https://paddle-model-ecology.bj.bcebos.com/paddlex/official_inference_model/paddle3.0.0/PP-OCRv6_small_rec_onnx_infer.tar>

## rec label (`keys.txt`)

本地文件：`keys.txt`（配套 `rec.onnx` 词表），提取自 `PP-OCRv6_small_rec_onnx_infer.tar/inference.yml`
