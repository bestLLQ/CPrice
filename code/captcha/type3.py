
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

from PIL import Image

from .errors import ImageRecognitionError
from .images import open_image

ROWS = 2
COLS = 3
MIN_MATCH_SCORE = 0.002
_MODEL_CACHE: tuple[Any, Any, Any] | None = None




_ALIASES: dict[str, tuple[str, ...]] = {
    "火车": ("locomotive", "railroad car", "freight car", "railcar", "bullet train"),
    "汽车": (
        "car", "automobile", "minivan", "minibus", "moving van", "beach wagon", "cab",
        "jeep", "limousine", "convertible", "sports car", "passenger car",
        "racer", "ambulance", "police van", "tow truck", "trailer truck",
    ),
    "自行车": ("bicycle", "mountain bike", "tricycle", "jinrikisha"),
    "摩托车": ("moped", "motorcycle", "motor scooter"),
    "公交车": ("minibus", "school bus", "trolleybus"),
    "卡车": ("moving van", "garbage truck", "fire engine", "trailer truck", "tow truck"),
    "飞机": ("airliner", "warplane", "space shuttle"),
    "船": (
        "boat", "canoe", "gondola", "catamaran", "trimaran", "speedboat",
        "fireboat", "lifeboat", "pirate", "ship", "watercraft", "vessel",
        "sailboat", "yacht", "cruise",
    ),
    "马": ("sorrel", "buckskin", "horse"),
    "猫": ("cat", "tabby", "siamese", "persian cat", "tiger cat"),
    "狗": (
        "dog", "retriever", "terrier", "hound", "spaniel", "poodle", "collie",
        "shepherd", "mastiff", "chihuahua", "dingo", "husky", "malamute",
        "dalmatian", "pug", "beagle", "boxer", "pointer", "setter", "vizsla",
        "redbone", "bloodhound", "groenendael", "malinois", "kelpie",
        "otterhound", "saluki", "whippet", "borzoi", "deerhound", "elkhound",
        "basenji", "pekinese", "shih-tzu", "papillon", "schnauzer",
        "komondor", "kuvasz", "schipperke", "briard", "rottweiler",
        "doberman", "pinscher", "appenzeller", "entlebucher",
    ),
    "篮球": ("basketball",),
    "足球": ("soccer ball",),
    "排球": ("volleyball",),
    "网球": ("tennis ball",),
    "棒球": ("baseball",),
    "台球": ("pool ball",),
    "房子": ("house", "mobile home", "boathouse", "church", "castle", "palace", "monastery"),
    "桥": ("bridge", "viaduct"),
    "山": ("volcano", "alp", "valley"),
    "海": ("seashore", "lakeside", "coral reef"),
    "花": (
        "daisy", "sunflower", "rose", "yellow lady's slipper", "bird of paradise",
        "lotus", "dandelion", "poppy",
    ),
    "水果": (
        "apple", "orange", "banana", "strawberry", "pineapple", "pomegranate",
        "lemon", "fig", "custard apple",
    ),
    "苹果": ("granny smith", "apple",),
    "香蕉": ("banana",),
    "橙子": ("orange",),
    "草莓": ("strawberry",),
    "电脑": ("laptop", "desktop computer", "notebook", "computer keyboard"),
    "手机": ("cellphone", "cellular telephone"),
    "键盘": ("computer keyboard", "typewriter keyboard"),
    "书": ("book jacket", "comic book", "notebook"),
    "钟": ("wall clock", "analog clock"),
    "杯子": ("coffee mug", "cup"),
    "瓶子": ("beer bottle", "wine bottle", "water bottle"),
    "椅子": ("folding chair", "rocking chair", "barber chair", "throne"),
    "桌子": ("dining table", "desk"),
    "沙发": ("studio couch",),
    "电视": ("television",),
    "吉他": ("acoustic guitar", "electric guitar"),
    "钢琴": ("grand piano", "upright"),
    "鼓": ("drum",),
    "帽子": ("cowboy hat", "sombrero", "bonnet", "mortarboard"),
    "鞋": ("running shoe", "sandal", "boot"),
    "眼镜": ("sunglasses",),
    "蛋糕": ("cake",),
    "披萨": ("pizza",),
    "面包": ("bagel", "pretzel", "french loaf"),
}

_WORD_SYNONYMS = {
    "单车": "自行车",
    "脚踏车": "自行车",
    "小汽车": "汽车",
    "轿车": "汽车",
    "私家车": "汽车",
    "列车": "火车",
    "客车": "公交车",
    "巴士": "公交车",
    "货车": "卡车",
    "狗狗": "狗",
    "猫咪": "猫",
    "小花": "花",
    "鲜花": "花",
    "皮球": "篮球",
}


@dataclass(slots=True)
class Type3Match:
    words: list[str]
    order: list[int]
    scores: list[float]
    cell_labels: list[list[tuple[str, float]]]
    confident: bool

    @property
    def score_matrix(self) -> list[list[float]]:
        return [[round(v, 6) for v in row] for row in self._score_matrix]

    _score_matrix: list[list[float]]


def split_prompt_words(text: str) -> list[str]:
    cleaned = re.sub(r"\s+", "", str(text or ""))
    cleaned = cleaned.replace("请依次点击包含", "").replace("依次点击", "")
    cleaned = cleaned.replace("包含", "").replace("的图片", "")
    cleaned = re.sub(r"^[：:，,、;；]+|[：:，,、;；]+$", "", cleaned)
    parts = [p for p in re.split(r"[，,、;；/|]+", cleaned) if p]
    words: list[str] = []
    for part in parts:
        word = _WORD_SYNONYMS.get(part, part)
        if word and word not in words:
            words.append(word)
    return words


def _preprocess_prompt(image: Image.Image) -> Image.Image:
    rgba = image.convert("RGBA")
    white = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    gray = Image.alpha_composite(white, rgba).convert("L")
    scale = max(1, min(12, int(round(1200 / max(gray.width, 1)))))
    return gray.resize((gray.width * scale, gray.height * scale), Image.Resampling.LANCZOS)


def _run_vision_ocr(path: Path) -> str:
    swift = shutil.which("swift")
    script = Path(__file__).with_name("_vision_ocr.swift")
    if not swift or not script.exists():
        return ""
    proc = subprocess.run(
        [swift, str(script), str(path)], capture_output=True, timeout=45,
    )
    if proc.returncode != 0:
        return ""
    return proc.stdout.decode("utf-8", "replace").strip()


def ocr_prompt(image: Any) -> str:
    prepared = _preprocess_prompt(open_image(image))
    with tempfile.TemporaryDirectory(prefix="captcha_type3_") as tmp:
        path = Path(tmp) / "prompt.png"
        prepared.save(path)
        text = _run_vision_ocr(path)
        if text:
            return text

        tesseract = shutil.which("tesseract")
        if tesseract:
            proc = subprocess.run(
                [tesseract, str(path), "stdout", "-l", "chi_sim", "--psm", "7"],
                capture_output=True, timeout=20,
            )
            if proc.returncode == 0:
                return proc.stdout.decode("utf-8", "replace").strip()
    return ""


def _cell_images(image: Image.Image) -> list[Image.Image]:
    image = image.convert("RGB")
    width, height = image.size
    cells: list[Image.Image] = []
    for row in range(ROWS):
        for col in range(COLS):
            left = round(col * width / COLS)
            right = round((col + 1) * width / COLS)
            top = round(row * height / ROWS)
            bottom = round((row + 1) * height / ROWS)
            cells.append(image.crop((left, top, right, bottom)))
    return cells


def classify_cells(image: Any, top_k: int = 20) -> list[list[tuple[str, float]]]:
    global _MODEL_CACHE
    if _MODEL_CACHE is None:
        try:
            import torch
            from torchvision import models, transforms
        except Exception as exc:
            raise ImageRecognitionError("顺序点选题需要 torch/torchvision") from exc

        weights = models.EfficientNet_B0_Weights.DEFAULT
        model = models.efficientnet_b0(weights=weights).eval()
        transform = transforms.Compose([
            transforms.Resize(256),
            transforms.CenterCrop(224),
            transforms.ToTensor(),
            transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225]),
        ])
        _MODEL_CACHE = (torch, model, (weights.meta["categories"], transform))
    torch, model, meta = _MODEL_CACHE
    categories, transform = meta
    cells = _cell_images(open_image(image))
    batch = torch.stack([transform(cell) for cell in cells])
    with torch.no_grad():
        probs = model(batch).softmax(1)
        values, indices = probs.topk(min(top_k, probs.shape[1]), dim=1)
    return [
        [(str(categories[int(i)]), float(v)) for v, i in zip(row_v, row_i)]
        for row_v, row_i in zip(values, indices)
    ]


def _run_vision_classify(paths: Sequence[Path]) -> list[list[tuple[str, float]]] | None:
    swift = shutil.which("swift")
    script = Path(__file__).with_name("_vision_classify.swift")
    if not swift or not script.exists() or not paths:
        return None
    proc = subprocess.run(
        [swift, str(script), *[str(path) for path in paths]],
        capture_output=True, timeout=60,
    )
    if proc.returncode != 0:
        return None
    rows: list[list[tuple[str, float]]] = []
    for line in proc.stdout.decode("utf-8", "replace").splitlines():
        fields = line.split("\t")
        if len(fields) < 3 or fields[0] == "ERR":
            continue
        labels: list[tuple[str, float]] = []
        for i in range(1, len(fields) - 1, 2):
            try:
                labels.append((fields[i], float(fields[i + 1])))
            except ValueError:
                continue
        rows.append(labels)
    return rows if len(rows) == len(paths) else None


def classify_cells_vision(image: Any) -> list[list[tuple[str, float]]] | None:
    cells = _cell_images(open_image(image))
    with tempfile.TemporaryDirectory(prefix="captcha_type3_cells_") as tmp:
        paths = []
        for i, cell in enumerate(cells):
            path = Path(tmp) / f"{i}.png"
            cell.save(path)
            paths.append(path)
        return _run_vision_classify(paths)


def classify_cells_combined(image: Any, top_k: int = 50) -> list[list[tuple[str, float]]]:
    vision = classify_cells_vision(image)
    try:
        imagenet = classify_cells(image, top_k=top_k)
    except ImageRecognitionError:
        if vision:
            return vision
        raise
    if not vision:
        return imagenet
    return [v + e for v, e in zip(vision, imagenet)]


def _canonical_word(word: str) -> str:
    word = re.sub(r"\s+", "", str(word or ""))
    return _WORD_SYNONYMS.get(word, word)


def _label_score(word: str, labels: Sequence[tuple[str, float]]) -> float:
    aliases = _ALIASES.get(_canonical_word(word))
    if not aliases:
        return 0.0
    best = 0.0
    for label, prob in labels:
        normalized = label.lower().replace("_", " ").replace("-", " ")
        if any(alias in normalized for alias in aliases):
            best = max(best, float(prob))
    return best


def score_words(words: Sequence[str], cells: Sequence[Sequence[tuple[str, float]]]
                ) -> list[list[float]]:
    return [[_label_score(word, labels) for labels in cells] for word in words]


def _best_assignment(matrix: Sequence[Sequence[float]]) -> tuple[list[int], list[float]]:
    n_words = len(matrix)
    n_cells = len(matrix[0]) if matrix else 0
    if n_words == 0 or n_words > n_cells:
        raise ImageRecognitionError("提示词数量与六宫格不匹配")

    neg_inf = -1e30
    dp: dict[tuple[int, int], tuple[float, list[int]]] = {(0, 0): (0.0, [])}
    for wi in range(n_words):
        nxt: dict[tuple[int, int], tuple[float, list[int]]] = {}
        for (mask, _used), (total, order) in dp.items():
            for ci in range(n_cells):
                if mask & (1 << ci):
                    continue
                value = matrix[wi][ci]
                if value <= 0:
                    continue
                key = (mask | (1 << ci), wi + 1)
                candidate = (total + value, order + [ci])
                if key not in nxt or candidate[0] > nxt[key][0]:
                    nxt[key] = candidate
        dp = nxt
        if not dp:
            break

    if not dp:
        raise ImageRecognitionError("提示词没有匹配到任何图片")
    _total, order = max(dp.values(), key=lambda item: item[0])
    scores = [matrix[i][order[i]] for i in range(n_words)]
    return order, scores


def recognize_type3(prompt_image: Any, bg_image: Any, *,
                    words: Sequence[str] | None = None,
                    click_order: Sequence[int] | None = None) -> Type3Match:
    prompt_words = [_canonical_word(w) for w in (words or []) if str(w).strip()]
    if not prompt_words:
        text = ocr_prompt(prompt_image)
        prompt_words = split_prompt_words(text)
    if not prompt_words:
        raise ImageRecognitionError("顺序点选题提示文字 OCR 失败")

    if click_order is not None:
        order = [int(i) for i in click_order]
        if len(order) != len(prompt_words):
            raise ImageRecognitionError(
                f"--click-order 需要 {len(prompt_words)} 项，收到 {len(order)} 项")
        if any(i < 0 or i >= ROWS * COLS for i in order) or len(set(order)) != len(order):
            raise ImageRecognitionError("--click-order 必须是 0..5 中互不重复的格子")
        try:
            cell_labels = classify_cells_combined(bg_image)
            matrix = score_words(prompt_words, cell_labels)
            scores = [matrix[i][order[i]] for i in range(len(prompt_words))]
        except ImageRecognitionError:
            cell_labels, matrix = [], [[0.0] * (ROWS * COLS) for _ in prompt_words]
            scores = [0.0] * len(prompt_words)
        return Type3Match(prompt_words, order, scores, cell_labels, True,
                          _score_matrix=matrix)

    cell_labels = classify_cells_combined(bg_image)
    matrix = score_words(prompt_words, cell_labels)
    order, scores = _best_assignment(matrix)
    confident = all(score >= MIN_MATCH_SCORE for score in scores)
    if not confident:
        detail = ", ".join(f"{w}:{s:.4f}" for w, s in zip(prompt_words, scores))
        raise ImageRecognitionError(
            f"顺序点选题识别不确定（{detail}）；可用 --click-order 手动指定")
    return Type3Match(prompt_words, order, scores, cell_labels, True,
                      _score_matrix=matrix)
