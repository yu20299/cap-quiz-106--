import json
import re
from pathlib import Path
import fitz  # PyMuPDF

RAW_DIR = Path("raw_cap")
DATA_DIR = Path("data")
ASSETS_DIR = Path("assets")
CATALOG_FILE = Path("catalog.js")

SUBJECT_MAP = {
    "國文": {"code": "chi", "name": "國文", "duration": 70},
    "英語": {"code": "eng", "name": "英語（閱讀）", "duration": 60},
    "數學": {"code": "math", "name": "數學", "duration": 80},
    "社會": {"code": "soc", "name": "社會", "duration": 70},
    "自然": {"code": "sci", "name": "自然", "duration": 70},
}

DEFAULT_CUTOFFS = {
    "chi": {"A++": 40, "A+": 38, "A": 36, "B++": 31, "B+": 26, "B": 18},
    "eng": {"A++": 41, "A+": 39, "A": 37, "B++": 31, "B+": 24, "B": 15},
    "math": {"A++": 23, "A+": 21, "A": 19, "B++": 15, "B+": 12, "B": 8},
    "soc": {"A++": 50, "A+": 47, "A": 44, "B++": 37, "B+": 29, "B": 20},
    "sci": {"A++": 46, "A+": 44, "A": 41, "B++": 34, "B+": 26, "B": 17},
}

VISUAL_HINTS = (
    "附圖", "如圖", "右圖", "左圖", "下圖", "上圖", "圖(", "圖（",
    "附表", "如表", "右表", "下表", "表(", "表（", "示意圖", "座標", "實驗裝置"
)


def parse_answers(year_dir: Path) -> dict:
    """從參考答案與試題疑義釋復 PDF 解析各科標準答案（支援送分/多選）"""
    answers = {v["code"]: {} for v in SUBJECT_MAP.values()}
    ans_files = list(year_dir.glob("*參考答案*.pdf"))
    for pdf_path in ans_files:
        doc = fitz.open(pdf_path)
        full_text = "\n".join(page.get_text("text") for page in doc)
        doc.close()

        current_subj = None
        for line in full_text.splitlines():
            line_clean = line.strip()
            for kw, info in SUBJECT_MAP.items():
                if kw in line_clean and len(line_clean) < 20:
                    current_subj = info["code"]
            if not current_subj:
                continue
            # 擷取題號與答案配對（例如 1 A 2 B 或 01 C）
            pairs = re.findall(r"\b(\d{1,2})\s*([A-D](?:或[A-D])*|送分)\b", line_clean)
            for qnum, ans in pairs:
                answers[current_subj][int(qnum)] = ans

    # 套用試題疑義釋復更正
    errata_files = list(year_dir.glob("*疑義*.pdf")) + list(year_dir.glob("*釋復*.pdf"))
    for pdf_path in errata_files:
        doc = fitz.open(pdf_path)
        text = "\n".join(page.get_text("text") for page in doc)
        doc.close()
        for kw, info in SUBJECT_MAP.items():
            subj_code = info["code"]
            for m in re.finditer(
                rf"{kw}[^\n]*?第\s*(\d{{1,2}})\s*題[^\n]*?(?:答案更正為|一律給分|送分|均給分)\s*([A-D]或[A-D]|[A-D])?",
                text,
            ):
                qnum = int(m.group(1))
                new_ans = m.group(2) or "送分"
                if qnum in answers[subj_code]:
                    answers[subj_code][qnum] = new_ans

    return answers


def parse_pass_rates(year_dir: Path) -> dict:
    """解析各題官方通過率"""
    rates = {v["code"]: {} for v in SUBJECT_MAP.values()}
    rate_files = list(year_dir.glob("*通過率*.pdf"))
    for pdf_path in rate_files:
        doc = fitz.open(pdf_path)
        full_text = "\n".join(page.get_text("text") for page in doc)
        doc.close()
        current_subj = None
        for line in full_text.splitlines():
            for kw, info in SUBJECT_MAP.items():
                if kw in line and len(line.strip()) < 25:
                    current_subj = info["code"]
            if not current_subj:
                continue
            # 常見格式: 題號 通過率(0.xx 或 xx%)
            for m in re.finditer(r"\b(\d{1,2})\s+(0\.\d{2}|\d{1,2}(?:\.\d+)?%)", line):
                qnum = int(m.group(1))
                val_str = m.group(2)
                val = float(val_str[:-1]) / 100.0 if val_str.endswith("%") else float(val_str)
                if 0.0 <= val <= 1.0:
                    rates[current_subj][qnum] = round(val, 4)
    return rates


def extract_questions_from_exam(
    pdf_path: Path,
    year: str,
    subj_code: str,
    ans_map: dict,
    rate_map: dict,
    year_asset_dir: Path,
) -> list:
    doc = fitz.open(pdf_path)
    questions = []
    page_texts = []

    for page_idx, page in enumerate(doc):
        txt = page.get_text("text")
        page_texts.append((page_idx, txt))

    # 合併全文並依題號切分
    combined_blocks = []
    for page_idx, txt in page_texts:
        # 過濾頁首頁尾雜訊
        lines = [
            ln for ln in txt.splitlines()
            if not re.match(r"^(?:請翻頁繼續作答|第\s*\d+\s*頁|共\s*\d+\s*頁|\d+年國中教育會考)$", ln.strip())
        ]
        combined_blocks.append((page_idx, "\n".join(lines)))

    # 逐頁解析題號與選項
    q_pattern = re.compile(
        r"(?:^|\n)\s*(\d{1,2})\.\s*(.+?)(?=\n\s*\(A\)|\(A\))",
        re.DOTALL,
    )
    opt_pattern = re.compile(
        r"\(A\)\s*(.+?)\s*\(B\)\s*(.+?)\s*\(C\)\s*(.+?)\s*\(D\)\s*(.+?)(?=\n\s*\d{1,2}\.|\n\s*請閱讀|\n\s*題組|$)",
        re.DOTALL,
    )

    seen_qnums = set()
    for page_idx, page_txt in combined_blocks:
        # 偵測本頁題組引文
        shared_passage = None
        grp_match = re.search(
            r"((?:請閱讀|閱讀)以下[^\n]*?(?:回答|作答)\s*(\d{1,2})\s*[～~至-]\s*(\d{1,2})\s*題[^\n]*\n.+?)(?=\n\s*\2\.)",
            page_txt,
            re.DOTALL,
        )
        grp_range = None
        if grp_match:
            shared_passage = re.sub(r"\s+", " ", grp_match.group(1)).strip()
            grp_range = (int(grp_match.group(2)), int(grp_match.group(3)))

        for qm in q_pattern.finditer(page_txt):
            qnum = int(qm.group(1))
            if qnum in seen_qnums or qnum > 65:
                continue
            rest_text = page_txt[qm.end():]
            om = opt_pattern.match(rest_text)
            if not om:
                continue

            seen_qnums.add(qnum)
            stem_raw = re.sub(r"[ \t]+", " ", qm.group(2)).strip()
            choices = {
                "A": re.sub(r"\s+", " ", om.group(1)).strip(),
                "B": re.sub(r"\s+", " ", om.group(2)).strip(),
                "C": re.sub(r"\s+", " ", om.group(3)).strip(),
                "D": re.sub(r"\s+", " ", om.group(4)).strip(),
            }

            is_group = grp_range and (grp_range[0] <= qnum <= grp_range[1])
            needs_img = any(h in stem_raw for h in VISUAL_HINTS) or (
                is_group and shared_passage and any(h in shared_passage for h in VISUAL_HINTS)
            )

            img_rel_path = None
            if needs_img:
                img_filename = f"{subj_code}_p{page_idx + 1:02d}.png"
                img_full_path = year_asset_dir / img_filename
                if not img_full_path.exists():
                    # 高解析度輸出原卷該頁圖檔，確保圖表文字清晰無裁切遺漏
                    pix = doc[page_idx].get_pixmap(dpi=180)
                    pix.save(str(img_full_path))
                img_rel_path = f"assets/{year}/{img_filename}"

            ans = ans_map.get(qnum, "A")
            pr = rate_map.get(qnum, None)

            questions.append({
                "id": f"CAP-{year}-{subj_code.upper()}-{qnum:03d}",
                "year": year,
                "subject": subj_code,
                "qNum": qnum,
                "groupId": f"CAP-{year}-{subj_code.upper()}-G{grp_range[0]}" if is_group else None,
                "sharedText": shared_passage if is_group else None,
                "stem": f"{qnum}. {stem_raw}",
                "image": img_rel_path,
                "choices": choices,
                "answer": ans,
                "passRate": pr,
                "sourcePage": page_idx + 1,
            })

    doc.close()
    questions.sort(key=lambda x: x["qNum"])
    return questions


def build_all():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)

    available_years = []
    year_stats = {}

    if not RAW_DIR.exists():
        print("找不到 raw_cap/ 資料夾，請先執行 python download_cap.py 下載試題。")
        return

    for year_dir in sorted(RAW_DIR.iterdir(), key=lambda p: p.name):
        if not year_dir.is_dir() or not year_dir.name.isdigit():
            continue
        year = year_dir.name
        print(f"\n=== 正在解析 {year} 年會考題庫 ===")
        year_asset_dir = ASSETS_DIR / year
        year_asset_dir.mkdir(parents=True, exist_ok=True)

        ans_all = parse_answers(year_dir)
        rates_all = parse_pass_rates(year_dir)
        all_questions = []
        subj_counts = {}

        for kw, info in SUBJECT_MAP.items():
            subj_code = info["code"]
            exam_pdfs = [
                p for p in year_dir.glob(f"*{kw}*.pdf")
                if not any(x in p.name for x in ("答案", "疑義", "釋復", "對照", "通過率", "聽力"))
            ]
            if not exam_pdfs:
                print(f"  [缺少] {year} 年 {info['name']} 試題 PDF")
                continue

            qs = extract_questions_from_exam(
                exam_pdfs[0],
                year,
                subj_code,
                ans_all.get(subj_code, {}),
                rates_all.get(subj_code, {}),
                year_asset_dir,
            )
            all_questions.extend(qs)
            subj_counts[subj_code] = len(qs)
            print(f"  [完成] {info['name']}: 解析 {len(qs)} 題")

        if all_questions:
            payload = {
                "year": year,
                "cutoffs": DEFAULT_CUTOFFS,
                "questions": all_questions,
            }
            out_js = DATA_DIR / f"{year}.js"
            js_text = (
                "window.CAP_DATA = window.CAP_DATA || {};\n"
                f'window.CAP_DATA["{year}"] = '
                + json.dumps(payload, ensure_ascii=False, indent=2)
                + ";\n"
            )
            out_js.write_text(js_text, encoding="utf-8")
            available_years.append(year)
            year_stats[year] = subj_counts

    if available_years:
        catalog_payload = {
            "years": sorted(available_years, reverse=True),
            "subjects": [
                {"code": "chi", "name": "國文科", "duration": 70, "total": 42},
                {"code": "eng", "name": "英語科（閱讀）", "duration": 60, "total": 43},
                {"code": "math", "name": "數學科（選擇）", "duration": 80, "total": 25},
                {"code": "soc", "name": "社會科", "duration": 70, "total": 54},
                {"code": "sci", "name": "自然科", "duration": 70, "total": 50},
            ],
            "counts": year_stats,
        }
        CATALOG_FILE.write_text(
            "window.CAP_CATALOG = "
            + json.dumps(catalog_payload, ensure_ascii=False, indent=2)
            + ";\n",
            encoding="utf-8",
        )
        print(f"\n已更新 catalog.js，共收錄年度: {', '.join(available_years)}")


if __name__ == "__main__":
    build_all()
