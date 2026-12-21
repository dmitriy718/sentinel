#!/usr/bin/env bash
# Zero-hardware synthetic RTSP loop for trying Sentinel without physical cameras.
# Publishes a 1280x720 15fps H.264 stream (or loops a supplied local MP4 file)
# to a local RTSP endpoint (default: rtsp://127.0.0.1:8554/demo).
#
# Usage:
#   bash scripts/demo_rtsp_loop.sh [optional_video.mp4] [rtsp_url]

set -euo pipefail

VIDEO_FILE="${1:-}"
RTSP_URL="${2:-rtsp://127.0.0.1:8554/demo}"

if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "Error: ffmpeg is required on PATH to run the synthetic demo RTSP loop." >&2
  exit 1
fi

echo "Publishing Sentinel demo RTSP stream to: ${RTSP_URL}"
echo "Add this URL in Sentinel's First-Run Camera Wizard (/setup). Press Ctrl+C to stop."

if [ -n "${VIDEO_FILE}" ]; then
  if [ ! -f "${VIDEO_FILE}" ]; then
    echo "Error: video file not found: ${VIDEO_FILE}" >&2
    exit 1
  fi
  exec ffmpeg -hide_banner -loglevel warning -re -stream_loop -1 \
    -i "${VIDEO_FILE}" \
    -c:v libx264 -preset veryfast -tune zerolatency -pix_fmt yuv420p \
    -g 30 -b:v 2000k -an \
    -f rtsp -rtsp_transport tcp "${RTSP_URL}"
else
  exec ffmpeg -hide_banner -loglevel warning -re \
    -f lavfi -i "testsrc2=size=1280x720:rate=15" \
    -c:v libx264 -preset veryfast -tune zerolatency -pix_fmt yuv420p \
    -g 30 -b:v 1500k -an \
    -f rtsp -rtsp_transport tcp "${RTSP_URL}"
fi
