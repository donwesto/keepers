"""Experiment: can a small, general classifier tell which way up a photo belongs?

Not part of the app. It only READS: the app's database (read-only connection) and
its cached thumbnails. Nothing is written except into experiments/rotation/results/.

Method
------
- Backbone: MobileNetV2 (ONNX Model Zoo, ImageNet-pretrained), run with OpenCV's DNN
  module -- no new Python packages. Its 1280-d pooled features describe an image.
- Labels for free: photos are assumed upright (those the old face detector flagged
  as possibly sideways are left out). Each is rotated 0/90/180/270 degrees
  clockwise; a 4-class softmax regression (numpy) learns to tell which.
- Fair split: whole folders go to either training or testing, so near-identical
  shots from one event can't inflate the score.
- Test-time augmentation (TTA): also look at the photo turned 3 more ways and
  combine the four opinions.

Reported
--------
- Accuracy on held-out folders (synthetic rotations), with and without TTA.
- The app's real question at several confidence thresholds: how many UPRIGHT photos
  would wrongly get a tag, and how many ROTATED ones get the right one.
- Real-world check: photos the user rotated in the app (rotation_audit), whose
  pre-rotation thumbnails are still cached -- genuinely sideways, answer known.
- Agreement with the old face-based suggestions; speed per photo.
- results/report.md and results/examples.html (thumbnails, embedded).

Run:  .venv/bin/python experiments/rotation/rotation_experiment.py [--train 2500 --test 800]
"""

from __future__ import annotations

import argparse
import base64
import json
import random
import sqlite3
import time
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
MODEL = HERE / "models" / "mobilenetv2-12.onnx"
RESULTS = HERE / "results"
APP_DATA = Path.home() / "Library" / "Application Support" / "Keepers"
DB = APP_DATA / "keepers.db"
THUMBS = APP_DATA / "thumbnails"
FEATURE_LAYER = "onnx_node!GlobalAveragePool_97"  # 1280-d pooled features (before the batch-1 Reshape)
MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)
SEED = 7


# --- data -------------------------------------------------------------------------

def load_rows(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """select id, sha256, directory, suggested_rotation from photos
           where is_deleted = 0 and coalesce(is_missing, 0) = 0
             and scan_status = 'ANALYZED' and sha256 is not null"""
    ).fetchall()
    return [
        {"id": r[0], "sha": r[1], "folder": r[2], "suggested": r[3], "thumb": THUMBS / f"{r[1]}.jpg"}
        for r in rows
        if (THUMBS / f"{r[1]}.jpg").exists()
    ]


def user_rotations(conn: sqlite3.Connection) -> list[dict]:
    """Photos the user turned in the app: follow each chain of rotations from the
    original content to the last one and sum them up. The original's thumbnail
    (if still cached) is a real sideways photo; net clockwise turn = the answer."""
    steps = conn.execute(
        "select old_sha256, new_sha256, direction from rotation_audit where result = 'SUCCESS' order by id"
    ).fetchall()
    nxt = {old: (new, direction) for old, new, direction in steps if old and new}
    produced = {new for _old, new, _d in steps if new}
    cases = []
    for start in nxt:
        if start in produced:
            continue  # not the original state of a chain
        sha, net = start, 0
        seen = set()
        while sha in nxt and sha not in seen:
            seen.add(sha)
            sha, direction = nxt[sha]
            net += 90 if direction == "RIGHT" else -90
        thumb = THUMBS / f"{start}.jpg"
        if thumb.exists():
            cases.append({"sha": start, "thumb": thumb, "fix_cw": net % 360})
    return cases


def folder_split(rows: list[dict], n_train: int, n_test: int) -> tuple[list[dict], list[dict]]:
    rng = random.Random(SEED)
    by_folder = defaultdict(list)
    for r in rows:
        by_folder[r["folder"]].append(r)
    folders = sorted(by_folder)
    rng.shuffle(folders)
    cut = int(len(folders) * 0.75)
    train = [r for f in folders[:cut] for r in by_folder[f]]
    test = [r for f in folders[cut:] for r in by_folder[f]]
    rng.shuffle(train)
    rng.shuffle(test)
    return train[:n_train], test[:n_test]


# --- features ---------------------------------------------------------------------

def letterbox(img: np.ndarray, size: int = 224) -> np.ndarray:
    """Fit the whole photo into a square on a neutral background (no cropping, no
    stretching: a squashed photo would leak its orientation through distortion)."""
    h, w = img.shape[:2]
    scale = size / max(h, w)
    resized = cv2.resize(img, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA)
    canvas = np.full((size, size, 3), (MEAN[::-1] * 255).astype(np.uint8), dtype=np.uint8)
    y, x = (size - resized.shape[0]) // 2, (size - resized.shape[1]) // 2
    canvas[y:y + resized.shape[0], x:x + resized.shape[1]] = resized
    return canvas


def rotate_cw(img: np.ndarray, k: int) -> np.ndarray:
    return np.rot90(img, k=-k).copy()  # k quarter turns clockwise


class Featurizer:
    def __init__(self) -> None:
        self.net = cv2.dnn.readNetFromONNX(str(MODEL))

    def __call__(self, images_bgr: list[np.ndarray]) -> np.ndarray:
        # One image per forward pass: the model file's final Reshape has batch size 1
        # baked in, and OpenCV validates the whole graph even for an earlier layer.
        out = []
        for img in images_bgr:
            rgb = cv2.cvtColor(letterbox(img), cv2.COLOR_BGR2RGB).astype(np.float32) / 255
            self.net.setInput(((rgb - MEAN) / STD).transpose(2, 0, 1)[None].copy())
            out.append(self.net.forward(FEATURE_LAYER).reshape(-1))
        return np.stack(out)


def features_all_rotations(featurize: Featurizer, paths: list[Path], batch: int = 32) -> np.ndarray:
    """(n, 4, 1280): features of each photo turned 0/90/180/270 degrees clockwise."""
    out = []
    for start in range(0, len(paths), batch):
        imgs = [cv2.imread(str(p)) for p in paths[start:start + batch]]
        stack = [rotate_cw(img, k) for img in imgs for k in range(4)]
        out.append(featurize(stack).reshape(len(imgs), 4, -1))
        done = min(start + batch, len(paths))
        if done % 512 < batch or done == len(paths):
            print(f"    {done}/{len(paths)}", flush=True)
    return np.concatenate(out)


# --- classifier -------------------------------------------------------------------

class SoftmaxRegression:
    def fit(self, x: np.ndarray, y: np.ndarray, l2: float = 1e-3, epochs: int = 400, lr: float = 0.05) -> "SoftmaxRegression":
        self.mu, self.sd = x.mean(0), x.std(0) + 1e-6
        z = (x - self.mu) / self.sd
        n, d = z.shape
        self.w, self.b = np.zeros((d, 4), np.float32), np.zeros(4, np.float32)
        onehot = np.eye(4, dtype=np.float32)[y]
        m_w = v_w = np.zeros_like(self.w)
        m_b = v_b = np.zeros_like(self.b)
        for t in range(1, epochs + 1):  # full-batch Adam
            p = self._softmax(z @ self.w + self.b)
            g_w = z.T @ (p - onehot) / n + l2 * self.w
            g_b = (p - onehot).mean(0)
            m_w, v_w = 0.9 * m_w + 0.1 * g_w, 0.999 * v_w + 0.001 * g_w**2
            m_b, v_b = 0.9 * m_b + 0.1 * g_b, 0.999 * v_b + 0.001 * g_b**2
            corr = np.sqrt(1 - 0.999**t) / (1 - 0.9**t)
            self.w -= lr * corr * m_w / (np.sqrt(v_w) + 1e-8)
            self.b -= lr * corr * m_b / (np.sqrt(v_b) + 1e-8)
        return self

    @staticmethod
    def _softmax(logits: np.ndarray) -> np.ndarray:
        e = np.exp(logits - logits.max(-1, keepdims=True))
        return e / e.sum(-1, keepdims=True)

    def proba(self, x: np.ndarray) -> np.ndarray:
        return self._softmax(((x - self.mu) / self.sd) @ self.w + self.b)


def predict(clf: SoftmaxRegression, feats4: np.ndarray, tta: bool) -> np.ndarray:
    """P(photo is turned k quarter turns clockwise from upright), shape (n, 4).
    feats4[:, j] are the features of the photo turned j more quarter turns; if the
    photo is at k, that view is at (k + j) % 4, so each view votes for k."""
    if not tta:
        return clf.proba(feats4[:, 0])
    log_p = np.zeros((feats4.shape[0], 4))
    for j in range(4):
        p_j = clf.proba(feats4[:, j])
        log_p += np.log(p_j[:, [(k + j) % 4 for k in range(4)]] + 1e-9)
    return SoftmaxRegression._softmax(log_p)


def fix_cw_degrees(k: int) -> int:
    """Turned k quarter turns clockwise -> rotate this far clockwise to fix it."""
    return (4 - k) % 4 * 90


# --- evaluation -------------------------------------------------------------------

def operating_points(p_upright_imgs: np.ndarray, p_rotated: np.ndarray, rotated_truth: np.ndarray) -> list[dict]:
    """A photo gets a tag when the most likely state isn't upright AND that state's
    probability is at least t."""
    rows = []
    for t in (0.5, 0.7, 0.8, 0.9, 0.95, 0.98):
        k_up, conf_up = p_upright_imgs.argmax(1), p_upright_imgs.max(1)
        false_tags = np.mean((k_up != 0) & (conf_up >= t))
        k_rot, conf_rot = p_rotated.argmax(1), p_rotated.max(1)
        tagged = (k_rot != 0) & (conf_rot >= t)
        rows.append({
            "threshold": t,
            "false_tag_rate_upright": float(false_tags),
            "rotated_tagged": float(tagged.mean()),
            "rotated_tagged_correct_angle": float((tagged & (k_rot == rotated_truth)).mean()),
        })
    return rows


def thumb_b64(path: Path, k_cw: int = 0, edge: int = 150) -> str:
    img = rotate_cw(cv2.imread(str(path)), k_cw)
    scale = edge / max(img.shape[:2])
    img = cv2.resize(img, (round(img.shape[1] * scale), round(img.shape[0] * scale)), interpolation=cv2.INTER_AREA)
    return base64.b64encode(cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])[1]).decode()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--train", type=int, default=2500, help="training photos (x4 rotations)")
    parser.add_argument("--test", type=int, default=800, help="held-out photos (x4 rotations)")
    parser.add_argument("--library-sample", type=int, default=1500, help="unseen photos to estimate real tag volume")
    args = parser.parse_args()
    RESULTS.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)

    rows = load_rows(conn)
    clean = [r for r in rows if r["suggested"] is None]
    flagged_by_faces = [r for r in rows if r["suggested"] is not None]
    train, test = folder_split(clean, args.train, args.test)
    used = {r["sha"] for r in train} | {r["sha"] for r in test}
    rng = random.Random(SEED + 1)
    unseen = [r for r in clean if r["sha"] not in used and r["folder"] not in {t["folder"] for t in train}]
    library_sample = rng.sample(unseen, min(args.library_sample, len(unseen)))
    face_sample = rng.sample(flagged_by_faces, min(400, len(flagged_by_faces)))
    real_cases = user_rotations(conn)
    print(f"{len(rows)} photos with thumbnails; train {len(train)}, test {len(test)}, "
          f"unseen sample {len(library_sample)}, face-flagged sample {len(face_sample)}, "
          f"user-rotated originals {len(real_cases)}")

    featurize = Featurizer()
    t0 = time.perf_counter()
    print("  features: training photos")
    f_train = features_all_rotations(featurize, [r["thumb"] for r in train])
    seconds_per_view = (time.perf_counter() - t0) / (len(train) * 4)
    print("  features: test photos")
    f_test = features_all_rotations(featurize, [r["thumb"] for r in test])
    print("  features: unseen library sample / face-flagged / user-rotated")
    f_lib = features_all_rotations(featurize, [r["thumb"] for r in library_sample])
    f_face = features_all_rotations(featurize, [r["thumb"] for r in face_sample]) if face_sample else None
    f_real = features_all_rotations(featurize, [c["thumb"] for c in real_cases]) if real_cases else None

    # Every photo in all four states: state k = turned k quarter turns clockwise.
    x_train = f_train.reshape(-1, f_train.shape[-1])
    y_train = np.tile(np.arange(4), len(train))
    t1 = time.perf_counter()
    clf = SoftmaxRegression().fit(x_train, y_train)
    train_seconds = time.perf_counter() - t1
    np.savez(RESULTS / "rotation_classifier.npz", w=clf.w, b=clf.b, mu=clf.mu, sd=clf.sd)

    # Held-out folders: each test photo in each of its four states; feats for state k
    # and its further turns are just a re-indexing of the four computed views.
    def states(f4: np.ndarray, k: int) -> np.ndarray:
        return f4[:, [(k + j) % 4 for j in range(4)]]

    report = {"counts": {"train": len(train), "test": len(test), "library_sample": len(library_sample),
                         "face_flagged_sample": len(face_sample), "user_rotated": len(real_cases)},
              "seconds_per_view": seconds_per_view, "train_seconds": train_seconds}
    for tta in (False, True):
        probs = {k: predict(clf, states(f_test, k), tta) for k in range(4)}
        acc = {k: float((probs[k].argmax(1) == k).mean()) for k in range(4)}
        p_rot = np.concatenate([probs[k] for k in (1, 2, 3)])
        truth = np.repeat([1, 2, 3], len(test))
        report[f"tta={tta}"] = {
            "accuracy_by_state": acc,
            "accuracy_overall": float(np.mean(list(acc.values()))),
            "operating_points": operating_points(probs[0], p_rot, truth),
        }
        print(f"  held-out accuracy (TTA={tta}): {report[f'tta={tta}']['accuracy_overall']:.3f} {acc}")

    p_lib = predict(clf, f_lib, tta=True)
    report["library_sample_tag_rate"] = {t: float(np.mean((p_lib.argmax(1) != 0) & (p_lib.max(1) >= t)))
                                         for t in (0.5, 0.8, 0.9, 0.95, 0.98)}
    if f_face is not None:
        p_face = predict(clf, f_face, tta=True)
        face_fix = np.array([r["suggested"] for r in face_sample])
        model_fix = np.array([fix_cw_degrees(k) for k in p_face.argmax(1)])
        report["face_flagged"] = {
            "model_says_upright": float(np.mean(p_face.argmax(1) == 0)),
            "model_agrees_with_face_angle": float(np.mean(model_fix == face_fix)),
        }
    if f_real is not None:
        p_real = predict(clf, f_real, tta=True)
        truth_fix = np.array([c["fix_cw"] for c in real_cases])
        model_fix = np.array([fix_cw_degrees(k) for k in p_real.argmax(1)])
        report["user_rotated"] = {
            "n": len(real_cases),
            "needed_rotation": int(np.sum(truth_fix != 0)),
            "correct": float(np.mean(model_fix == truth_fix)),
            "cases": [{"sha": c["sha"][:12], "truth_fix_cw": int(t), "model_fix_cw": int(m), "confidence": float(p.max())}
                      for c, t, m, p in zip(real_cases, truth_fix, model_fix, p_real)],
        }
        print(f"  user-rotated originals: {report['user_rotated']['correct']:.2f} correct of {len(real_cases)}")

    (RESULTS / "report.json").write_text(json.dumps(report, indent=2))
    write_markdown(report)
    write_examples(clf, p_lib, library_sample, f_face, face_sample, real_cases, f_real)
    print(f"  wrote {RESULTS / 'report.md'} and {RESULTS / 'examples.html'}")


def write_markdown(r: dict) -> None:
    lines = ["# Rotation classifier experiment", "",
             f"Train {r['counts']['train']} photos x4 rotations, test {r['counts']['test']} photos from **unseen folders** x4.",
             f"Speed: {r['seconds_per_view'] * 1000:.1f} ms per view on this Mac ({r['seconds_per_view'] * 4000:.0f} ms per photo with TTA); "
             f"classifier training {r['train_seconds']:.1f} s.", ""]
    for key in ("tta=False", "tta=True"):
        block = r[key]
        acc = block["accuracy_by_state"]
        lines += [f"## Held-out accuracy, {'with' if key.endswith('True') else 'without'} test-time augmentation", "",
                  f"Overall **{block['accuracy_overall']:.1%}** (upright {acc[0]:.1%}, 90° {acc[1]:.1%}, 180° {acc[2]:.1%}, 270° {acc[3]:.1%})", "",
                  "| Tag when confidence ≥ | Upright photos wrongly tagged | Rotated photos tagged | …with the right angle |",
                  "|---|---|---|---|"]
        lines += [f"| {o['threshold']} | {o['false_tag_rate_upright']:.1%} | {o['rotated_tagged']:.1%} | {o['rotated_tagged_correct_angle']:.1%} |"
                  for o in block["operating_points"]]
        lines.append("")
    lines += ["## Unseen photos from the library (assumed mostly upright)", "",
              "| Confidence ≥ | Share that would get a rotation tag |", "|---|---|"]
    lines += [f"| {t} | {v:.1%} |" for t, v in r["library_sample_tag_rate"].items()]
    if "face_flagged" in r:
        f = r["face_flagged"]
        lines += ["", "## Photos the old face detector flagged",
                  f"Model thinks upright: {f['model_says_upright']:.1%}; agrees with the face detector's angle: {f['model_agrees_with_face_angle']:.1%}"]
    if "user_rotated" in r:
        u = r["user_rotated"]
        lines += ["", "## Photos you rotated in the app (real ground truth)",
                  f"{u['n']} originals ({u['needed_rotation']} actually needed a turn); model right on **{u['correct']:.0%}**."]
    (RESULTS / "report.md").write_text("\n".join(lines) + "\n")


def write_examples(clf, p_lib, library_sample, f_face, face_sample, real_cases, f_real) -> None:
    """What a user would see: the model's most confident tags on unseen photos, a
    sample of its verdicts on face-flagged photos, and the user-rotated originals.
    Each shows the photo as stored and as the model would turn it."""
    def card(path: Path, k: int, conf: float, note: str = "") -> str:
        fixed = (4 - k) % 4  # quarter turns clockwise that undo state k
        return (f'<figure><div class="pair"><img src="data:image/jpeg;base64,{thumb_b64(path)}">'
                f'<span>→</span><img src="data:image/jpeg;base64,{thumb_b64(path, fixed)}"></div>'
                f'<figcaption>turn {fix_cw_degrees(k)}° · {conf:.0%}{" · " + note if note else ""}</figcaption></figure>')

    sections = []
    order = np.argsort(-np.where(p_lib.argmax(1) != 0, p_lib.max(1), 0))[:24]
    sections.append(("Most confident tags on unseen library photos (would these be right?)",
                     [card(library_sample[i]["thumb"], int(p_lib[i].argmax()), float(p_lib[i].max())) for i in order if p_lib[i].argmax() != 0]))
    if f_face is not None:
        p_face = predict(clf, f_face, tta=True)
        sections.append(("Photos the old face detector flagged: the model's verdict",
                         [card(face_sample[i]["thumb"], int(p_face[i].argmax()), float(p_face[i].max()),
                               f"faces said {face_sample[i]['suggested']}°") for i in range(min(24, len(face_sample)))]))
    if f_real is not None:
        p_real = predict(clf, f_real, tta=True)
        sections.append(("Photos you rotated yourself (original → model's fix)",
                         [card(c["thumb"], int(p_real[i].argmax()), float(p_real[i].max()), f"you turned {c['fix_cw']}°")
                          for i, c in enumerate(real_cases)]))
    body = "".join(f"<h2>{title}</h2><div class='grid'>{''.join(cards) or '<p>None.</p>'}</div>" for title, cards in sections)
    (RESULTS / "examples.html").write_text(f"""<!doctype html><meta charset="utf-8"><title>Rotation examples</title>
<style>body{{font:14px -apple-system,sans-serif;background:#1b1b1b;color:#ddd;margin:20px}}
.grid{{display:flex;flex-wrap:wrap;gap:14px}}figure{{margin:0;background:#262626;padding:8px;border-radius:6px}}
.pair{{display:flex;align-items:center;gap:6px}}.pair img{{max-width:150px;max-height:150px}}
figcaption{{font-size:12px;color:#aaa;margin-top:4px}}h2{{font-size:16px;margin-top:28px}}</style>
<h1>Rotation classifier: examples</h1>{body}""")


if __name__ == "__main__":
    main()
