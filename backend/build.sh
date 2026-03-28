#!/bin/bash
set -e
apt-get update && apt-get install -y tesseract-ocr tesseract-ocr-eng
pip install -r requirements.txt
