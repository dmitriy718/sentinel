"""Export collected false positive data in YOLO format for retraining.

Usage:
    python scripts/export_false_positives.py [--output /path/to/output]

Output structure:
    output/
    ├── images/          # JPEG frames from false positive alerts
    ├── labels/          # Empty .txt files (negative samples for YOLO)
    ├── dataset.yaml     # YOLO dataset config
    └── export_summary.json
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from sentinel.storage.false_positives import export_yolo_dataset


def main():
    parser = argparse.ArgumentParser(description="Export false positives for YOLO retraining")
    parser.add_argument("--output", help="Output directory (default: /mnt/sentinel-data/exports/fp_dataset)")
    parser.add_argument("--data-dir", default="/mnt/sentinel-data", help="Sentinel data directory")
    args = parser.parse_args()

    print("Exporting false positive data in YOLO format...")
    result = export_yolo_dataset(
        data_dir=args.data_dir,
        output_dir=args.output,
    )

    print(f"\nExported: {result.get('exported', 0)} samples")
    if result.get("class_distribution"):
        print("Class distribution of false positives:")
        for cls, count in result["class_distribution"].items():
            print(f"  {cls}: {count}")
    if result.get("output_dir"):
        print(f"\nDataset saved to: {result['output_dir']}")
        print("\nTo use in training, merge with your base COCO dataset:")
        print("  1. Copy images/ into your training images directory")
        print("  2. Copy labels/ into your training labels directory")
        print("  3. These negative samples teach YOLO to NOT detect in similar scenes")


if __name__ == "__main__":
    main()
