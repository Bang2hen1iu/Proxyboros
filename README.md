<div align="center">

<h1>Proxyboros: Motion-Faithful Dynamic Self-Intersection Repair for Rigged Mesh Animations</h1>

<p>
  <a href="https://openreview.net/forum?id=NmcA9Wzeu7&noteId=FFmtf7fJQh"><img src="https://img.shields.io/badge/%F0%9F%93%84%20Paper-OpenReview-b31b1b.svg?style=flat-square" alt="Paper"></a>
  <a href="https://anonymousiclr2724.github.io/Proxyboros"><img src="https://img.shields.io/badge/%F0%9F%8C%90%20Project%20Page-Demo-2ea44f.svg?style=flat-square" alt="Project Page"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/%C2%A9%20License-MITNC--1.0-f59e0b.svg?style=flat-square" alt="License: MITNC-1.0"></a>
</p>

</div>

This repository contains the official implementation of the following paper:

> **[Proxyboros: Motion-Faithful Dynamic Self-Intersection Repair for Rigged Mesh Animations (ICLR 2027)](https://openreview.net/forum?id=NmcA9Wzeu7&noteId=FFmtf7fJQh)**<br>
> Bangzhen Liu, Yuxin Yao*, Dapeng Wu, Junhui Hou

## Overview

<p align="center">
  <img src="assets/pipeline.png" alt="Overview of Proxyboros" width="100%">
</p>

Overview of **Proxyboros**. Each iteration first explores self-intersection repair directions in mesh space (**Mesh-Space Proxy Exploration, MSPE**) and retains the intermediate geometry as a proxy. The proxy then drives pose adaptation (**Proxy-Guided Pose Adaptation, PGPA**) under temporal B-spline controls and surface-aware geometric guidance. The resulting rigged sequence initiates the next round, gradually converting local repair directions into consistent skeletal motion.

## Installation

Proxyboros requires a CUDA-capable GPU, PyTorch with CUDA support, a matching CUDA toolkit (`nvcc`), and a C++ compiler to build the BVH self-intersection extension.

Tested with Python 3.11, PyTorch 2.6.0+cu124, NumPy 1.26.4, SciPy 1.16.1, potpourri3d, cholespy, robust-laplacian, PyYAML, Open3D 0.19.0, and Blender 5.0.1.

```bash
pip install -r requirements.txt
# Optional: Accelerates Penetration Volume Reduction (PVR) calculation in evaluate.py
pip install open3d
```

Install the [`torch-mesh-isect`](https://github.com/wonjongg/torch-mesh-isect) CUDA BVH extension (review its license and the [CUDA Samples](https://github.com/NVIDIA/cuda-samples) terms before installing):

```bash
git clone https://github.com/NVIDIA/cuda-samples.git ../cuda-samples
git -C ../cuda-samples checkout 4f735616ba599fe93cc2c6c85dcb4369260f9643
git clone https://github.com/wonjongg/torch-mesh-isect.git ../torch-mesh-isect
git -C ../torch-mesh-isect checkout 786957f14f514423607ec979df94654870727d20
export CUDA_SAMPLES_INC="$(realpath ../cuda-samples/Common)"
pip install --no-build-isolation ../torch-mesh-isect
python -c "import torch; from mesh_intersection.bvh_search_tree import BVH; print(torch.cuda.is_available())"
```

Blender (optional) is only required for extracting `.glb`/`.fbx` assets and exporting animated `.glb` outputs. Pass `--no-glb` to run repair without Blender.

## Data Preparation

### 1. Body Models (SMPL / SMPL-H only)

Requesting [SMPL](https://smpl.is.tue.mpg.de/) or [SMPL-H](https://mano.is.tue.mpg.de/) under their licenses and place the corresponding pose correction models at:

```text
deps/
  smpl/SMPL_NEUTRAL.npz
  smplh/SMPLH_NEUTRAL.npz
```

For SMPL's `.pkl` file, convert it to `.npz` using:

```bash
python tools/convert_smpl_pkl_to_npz.py /path/to/SMPL_NEUTRAL.pkl deps/smpl/SMPL_NEUTRAL.npz
```

For non-SMPL rigged meshes, we use pure linear blend skinning by setting `pose_correction_path: null`.

### 2. PoseShield Dataset

We use it as the primary benchmark in our paper, please obtain the dataset from the official [PoseShield](https://github.com/lzhyu/PoseShield) repository and process each sequence into `<dataset>/<sample>/animation/` structure as describing below.

### 3. Extracting Rigged Animations from `.glb` / `.fbx`

Use [`tools/extract.py`](tools/extract.py) to convert a rigged `.glb`, `.gltf`, or `.fbx` file (or a directory of files) into the expected `<sample>/animation/` file structure:

```bash
blender --background --python-exit-code 1 --python tools/extract.py -- \
    --input /path/to/character.fbx \
    --output data/my_dataset
```

### 4. Input Format

Each sample lives under `<dataset>/<sample>/animation/` and contains:

| File | Required Arrays | Shape & Description |
| --- | --- | --- |
| `skeleton_tpose.npz` | `mesh_vertices`, `mesh_faces` | `[V, 3]` rest vertices, `[F, 3]` (or `[F, 4]` quads) |
| `skeleton_tpose.npz` | `skinning_weights` | `[V, J]` per-vertex skinning weights |
| `skeleton_tpose.npz` | `parents`, `bone_names` | `[J]` parent indices (`-1` for root), `[J]` strings |
| `skeleton_tpose.npz` | `bone_heads`, `bone_tails`, `bone_global_transforms` | `[J, 3]`, `[J, 3]`, `[J, 4, 4]` rest transforms |
| `skeleton_sequence.npz` | `bone_global_transforms` | `[T, J, 4, 4]` per-frame global bone transforms |
| `skeleton_sequence.npz` | `root_transform`, `aligned_root_transform` | `[T, 4, 4]` optional; restores world root motion in GLB export |

## Usage

Three ready-to-use configurations are provided under `configs/`:

- [`configs/base_smpl.yaml`](configs/base_smpl.yaml): For SMPL 
- [`configs/base_smplh.yaml`](configs/base_smplh.yaml): For SMPL-H 
- [`configs/base_nonsmpl.yaml`](configs/base_nonsmpl.yaml): For general Non-SMPL rigs, you may need to adjust some hyperparameters according to the complexity of the target rigged mesh

By default `frame_count` is unset, which means the full animation sequence is optimized together. To run on a sub-clip, set `frame_start` and `frame_count` directly in the base config.

Examples:
```bash
# Run a single SMPL-H sample (with comparison + standalone repaired GLB export)
python repair.py \
    --base-config configs/base_smplh.yaml \
    --dataset-dir /path/to/PoseShield \
    --include <sample_id> \
    --export-repaired-glb

# Batch run for a batch of SMPL-H meshes
python repair.py \
    --base-config configs/base_smplh.yaml \
    --dataset-dir /path/to/PoseShield 

# Run a full Non-SMPL dataset without Blender export
python repair.py \
    --base-config configs/base_nonsmpl.yaml \
    --dataset-dir /path/to/non_smpl \
    --no-glb
```

### Outputs

Each run writes to `savepath` (default `results/<config>/<dataset>/<sample>/`):

- `initial/`, `best/`, `final/`: Rest T-pose (`skeleton_tpose.npz`, `obj_tpose.obj`), sequence transforms & vertices (`skeleton_sequence.npz`), and per-frame `.obj` meshes. `best/` corresponds to the iteration with the lowest valid rig-space collision count.
- `proxy_final/`: Final mesh-space proxy `.obj` sequence.
- `*_repair_state.pt`: Final B-spline controls, axis-angle pose deltas, final/best bone transforms, and best iteration metadata.
- `comparison/*_compare_mesh.glb`: Side-by-side `initial` / `best` / `final` animated GLB (when enabled).
- `comparison/*_repaired.glb`: Standalone repaired `best/` animated GLB (with `--export-repaired-glb`, or generated anytime via [`tools/export_mesh.py`](tools/export_mesh.py)).

To export a standalone repaired GLB from an existing output folder:

```bash
blender --background --python-exit-code 1 --python tools/export_mesh.py -- \
    --exp-dir results/base_smplh/PoseShield/sample_id \
    --output results/base_smplh/PoseShield/sample_id/comparison/repaired.glb \
    --mode repaired \
    --pose-correction-path deps/smplh/SMPLH_NEUTRAL.npz
```

## Quantitative Evaluation

All metrics reported in paper can bo obtained by [`evaluate.py`](evaluate.py) for either a single sample (`--exp-dir`) or a full batch directory (`--parent-dir`).
### Metrics

| Metric | Direction | Description |
| --- | :---: | --- |
| `PVR` | $\uparrow$ | Penetration Volume Reduction |
| `IFR` | $\uparrow$ | Intersecting Face Resolution |
| `SRS` | $\uparrow$ | Skeleton Rotation Similarity |
| `VD` | $\downarrow$ | Vertex Discrepancy |
| `VAD` | $\downarrow$ | Vertex Acceleration Difference |
| `VAM` | $\downarrow$ | Vertex Acceleration Magnitude |

### Examples

```bash
# Single SMPL / SMPL-H sample
python evaluate.py --preset smplh --exp-dir results/base_smplh/PoseShield/sample_id

# Multi-GPU batch evaluation for SMPL / SMPL-H
# Note: Volumetric PVR builds Open3D/Embree raycasting scenes on CPU per worker
python evaluate.py --preset smplh --parent-dir results/base_smplh/PoseShield \
    --devices 0,1 --sample-workers 2 --workers 1 --inside-threads 1

# Batch evaluation for Non-SMPL
python evaluate.py --preset nonsmpl --parent-dir results/base_nonsmpl/objaverse \
    --devices 0,1 --sample-workers 2
```

By default `--inside-backend auto` uses Open3D raycasting when `open3d` is installed and falls back to pure NumPy otherwise. Each run writes `metrics.json` and a tab-separated `evaluation_results.txt` (including an `__AVERAGE__` summary row).

### Reproduced PoseShield Results

Comparison between the results reported in Table 1 of our paper and reproduced by this release (`configs/base_smplh.yaml`) on the 100 SMPL-H PoseShield sequences:

<table>
  <thead>
    <tr>
      <th rowspan="2" align="left">Methods</th>
      <th colspan="2" align="center">Repair Quality</th>
      <th colspan="2" align="center">Pose Preservation</th>
      <th colspan="2" align="center">Motion Fidelity</th>
    </tr>
    <tr>
      <th align="center">PVR (%)&uarr;</th>
      <th align="center">IFR (%)&uarr;</th>
      <th align="center">SRS (%)&uarr;</th>
      <th align="center">VD&darr; (&times;10<sup>-2</sup>)</th>
      <th align="center">VAD&darr; (&times;10<sup>-3</sup>)</th>
      <th align="center">VAM&darr; (&times;10<sup>-3</sup>)</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td align="left">Ours (Paper, Table 1)</td>
      <td align="center">94.64</td>
      <td align="center">89.73</td>
      <td align="center">93.46</td>
      <td align="center">5.630</td>
      <td align="center">0.607</td>
      <td align="center">2.202</td>
    </tr>
    <tr>
      <td align="left">Ours (Release)</td>
      <td align="center">94.61</td>
      <td align="center">89.74</td>
      <td align="center">93.45</td>
      <td align="center">5.624</td>
      <td align="center">0.605</td>
      <td align="center">2.200</td>
    </tr>
  </tbody>
</table>

> **Note:** The release version has been further optimized for speed, running faster while producing reproducible results closely aligned with those reported in our paper.

## Repository Structure

```text
.
├── repair.py                      # Main repair entry point (single clip or dataset)
├── evaluate.py                    # Unified single-sample & multi-GPU evaluation CLI
├── assets/
│   └── pipeline.png               # Method overview figure
├── configs/
│   ├── base_smpl.yaml             # SMPL (24-joint) configuration
│   ├── base_smplh.yaml            # SMPL-H (52-joint) configuration
│   └── base_nonsmpl.yaml          # General Non-SMPL rigged character configuration
├── src/
│   ├── pipeline.py                # Progressive Mesh-Rig Optimization (PMRO) loop
│   ├── profiling.py               # Opt-in stage wall-clock profiler
│   ├── core/                      # MSPE, PGPA, B-spline, FK/LBS, correctives, collisions & I/O
│   └── evaluation/                # Metrics, skinning partition, PVR, and batch runner
└── tools/
    ├── extract.py                 # Extract .glb/.gltf/.fbx into Proxyboros NPZ format (Blender)
    ├── export_mesh.py             # Export 3-way comparison or standalone repaired GLB (Blender)
    └── convert_smpl_pkl_to_npz.py # Convert SMPL .pkl body models to .npz
```

## Citation

If you find our work useful in your research, please consider citing:

```bibtex
@inproceedings{liu2027proxyboros,
  title     = {Proxyboros: Motion-Faithful Dynamic Self-Intersection Repair for Rigged Mesh Animations},
  author    = {Liu, Bangzhen and Yao, Yuxin and Wu, Dapeng and Hou, Junhui},
  booktitle = {International Conference on Learning Representations},
  year      = {2027}
}
```

## Acknowledgements

This codebase builds on [ISIR](https://github.com/wonjongg/instant-mesh-intersection-repair), [Large Steps](https://github.com/rgl-epfl/large-steps-pytorch), and [torch-mesh-isect](https://github.com/wonjongg/torch-mesh-isect). Please obtain [SMPL](https://smpl.is.tue.mpg.de/) and [SMPL-H](https://mano.is.tue.mpg.de/) body models under their respective licenses.

## License

This repository is released under the [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE) (`SPDX-License-Identifier: LicenseRef-MITNC-1.0`).


