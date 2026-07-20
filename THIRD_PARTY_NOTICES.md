# Third-party notices

Sentinel uses third-party software. This file is a release checkpoint, not a
substitute for the license files installed with each dependency.

## Ultralytics

The portable YOLO runtime and default YOLOv8 model weights are provided by the
Ultralytics project under AGPL-3.0. Sentinel is therefore distributed under
AGPL-3.0-or-later in this repository. An organization that wants to distribute
Sentinel as closed-source or under incompatible commercial terms must obtain
and document the necessary commercial rights before doing so.

- Project: https://github.com/ultralytics/ultralytics
- License information: https://www.ultralytics.com/license
- Default asset registry: https://github.com/ultralytics/assets/releases

Every provisioned model must have adjacent `.sha256` and
`.provenance.json` files. The provenance record identifies the source,
license, acquisition method, and verified artifact digest.

## NVIDIA Jetson runtime

The Jetson container uses NVIDIA's JetPack-matched PyTorch image and is subject
to NVIDIA container, CUDA, TensorRT, and JetPack license terms. The Sentinel
image deliberately does not replace NVIDIA's Torch/CUDA stack with PyPI
packages. Operators are responsible for accepting the applicable NVIDIA terms.

## Other Python and JavaScript dependencies

Dependency manifests and hash locks identify the remaining packages and exact
versions. Their upstream license metadata remains installed with the packages.
Release operators must run the documented dependency and license review before
distribution.
