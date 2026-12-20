# Performance tools

For speeding up the CPU-heavy features (stabiliser, focus, ADC, Moon labels, plate solve) without changing what they compute.

- **`make_data.py`**: renders a fixed set of simulator frames with ground truth into `data/` (about 600 MB, not in git), so every code version is measured on the same pixels.
- **`check.py`**: measures results and speed on those frames, compares them with a baseline, and exits with 1 on any result that got worse. Its docstring explains the options and the tolerances.
- **`bench.py`**: a quick timing table per feature over focal lengths and ROI sizes, rendered fresh with the simulator. Its results are not checked.

Typical round:

```sh
python tools/perf/make_data.py                            # once
python tools/perf/check.py --baseline                     # on the code you start from
# ... change the code (or work in a git worktree) ...
python tools/perf/check.py                                # same checkout
PYTHONPATH=../other-worktree/src python tools/perf/check.py   # another checkout
```

- **Moon maps:** the code under test needs them in its own checkout's `data/lunar/`. Copy them into a fresh worktree.
- **Re-rendering:** the simulator's pictures depend on the code, so re-render `data/` only together with a new baseline.
