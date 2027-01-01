# OCR model

`ppocrv5_vi_rec.onnx` and `vi_dict.txt` come unmodified from
[dekthedev/PP-OCRv5-mobile-rec-vi-synth-RK3588](https://huggingface.co/dekthedev/PP-OCRv5-mobile-rec-vi-synth-RK3588)
(Apache-2.0), a fine-tune of PaddlePaddle/latin_PP-OCRv5_mobile_rec.

The stock PP-OCRv5 latin and PP-OCRv6 recognisers have no output for letters such as `ạ ế ộ ự`,
so they cannot read Vietnamese correctly. 
`PP-OCRv6_det_tiny.onnx` (text detection) is the unmodified PaddlePaddle PP-OCRv6 model in RapidOCR's ONNX
conversion (Apache-2.0).

SHA-256 of the recogniser: `7b024adc9b764447ed81704bf845c84ceb493bdf69b2f0053af2d29c184b84a3`
