import os
import torch
import numpy as np
import cv2
import base64
from flask import Flask, request, jsonify, send_from_directory
from flask_cors import CORS
from basicsr.models import create_model
from basicsr.utils import img2tensor, tensor2img
from basicsr.utils.options import parse

app = Flask(__name__, static_url_path='', static_folder='static')
CORS(app)

MODELS = {}

# -----------------------------
# Sharpening Function
# -----------------------------
def unsharp_mask(image, amount=1.2, kernel_size=(5,5), sigma=1.0):
    blurred = cv2.GaussianBlur(image, kernel_size, sigma)
    sharpened = cv2.addWeighted(image, 1 + amount, blurred, -amount, 0)
    return sharpened


# -----------------------------
# Load Models
# -----------------------------
def load_models():

    print("Loading NAFNet models...")

    configs = {
        "denoise": "options/test/SIDD/NAFNet-width64.yml",
        "deblur": "options/test/GoPro/NAFNet-width64.yml"
    }

    for name, config_path in configs.items():

        try:

            opt = parse(config_path, is_train=False)
            opt['dist'] = False
            opt['num_gpu'] = torch.cuda.device_count() if torch.cuda.is_available() else 0

            model = create_model(opt)

            MODELS[name] = model

            print(f"{name} model loaded.")

        except Exception as e:
            print(f"Failed to load {name}: {e}")


# -----------------------------
# Index Route
# -----------------------------
@app.route('/')
def index():
    return send_from_directory(app.static_folder, 'index.html')


# -----------------------------
# Image Processing Route
# -----------------------------
@app.route('/process', methods=['POST'])
def process():

    if 'image' not in request.files:
        return jsonify({"error": "No image uploaded"}), 400

    task = request.form.get('task', 'deblur')

    if task not in MODELS:
        return jsonify({"error": "Invalid task"}), 400

    file = request.files['image']
    img_bytes = file.read()

    nparr = np.frombuffer(img_bytes, np.uint8)

    img_bgr = cv2.imdecode(nparr, cv2.IMREAD_COLOR)

    if img_bgr is None:
        return jsonify({"error": "Invalid image"}), 400

    # -----------------------------
    # Preprocessing
    # -----------------------------

    img_rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
    img_rgb = img_rgb.astype(np.float32) / 255.0

    img_tensor = img2tensor(img_rgb, bgr2rgb=False, float32=True).unsqueeze(0)

    h, w = img_tensor.shape[2:]

    # pad to multiple of 32
    pad_h = (32 - h % 32) % 32
    pad_w = (32 - w % 32) % 32

    img_tensor = torch.nn.functional.pad(
        img_tensor,
        (0, pad_w, 0, pad_h),
        mode='reflect'
    )

    # -----------------------------
    # Inference
    # -----------------------------

    model = MODELS[task]

    with torch.no_grad():

        model.feed_data({'lq': img_tensor})
        model.test()

        visuals = model.get_current_visuals()

    output = visuals['result']

    output = output[:, :, :h, :w]

    sr_img = tensor2img([output], rgb2bgr=True)

    # -----------------------------
    # Post Processing
    # -----------------------------

    if task == "deblur":

        # CLAHE contrast enhancement
        lab = cv2.cvtColor(sr_img, cv2.COLOR_BGR2LAB)
        l, a, b = cv2.split(lab)

        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8,8))
        cl = clahe.apply(l)

        limg = cv2.merge((cl, a, b))
        sr_img = cv2.cvtColor(limg, cv2.COLOR_LAB2BGR)

        # detail enhancement
        sr_img = cv2.detailEnhance(sr_img, sigma_s=10, sigma_r=0.15)

        # final sharpening
        sr_img = unsharp_mask(sr_img)

    # -----------------------------
    # Encode Image
    # -----------------------------

    _, buffer = cv2.imencode('.png', sr_img)

    img_base64 = base64.b64encode(buffer).decode('utf-8')

    return jsonify({
        "result": f"data:image/png;base64,{img_base64}"
    })


# -----------------------------
# Run Server
# -----------------------------
if __name__ == '__main__':

    load_models()

    app.run(
        host='0.0.0.0',
        port=5005,
        debug=False
    )