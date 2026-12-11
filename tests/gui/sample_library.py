"""界面测试与截图用的虚构样例库：前 10 篇照设计稿 10c-directions.html 的样例，其余按种子生成。

全部是虚构的标题、作者与笔记；PDF 是几个字节的占位文件。
"""

from __future__ import annotations

import random
import shutil
from datetime import datetime, timedelta
from pathlib import Path

from papernest.core.models import Note, Paper, Section
from papernest.core.note_io import RESEARCH_NOTE_HEADING, dump_note
from papernest.core.vocab import Vocab
from tests.conftest import copy_small_library

TAGS = (
    "析氧",
    "水电解",
    "CO2RR",
    "原位表征",
    "膜电极",
    "单原子",
    "双极膜",
    "燃料电池",
    "析氢",
    "计算",
    "配位化学",
    "稳定性",
    "阴离子膜",
)
# (全名, ISO 缩写, 顶刊)
JOURNALS = (
    ("Joule", "", True),
    ("ACS Catalysis", "ACS Catal.", False),
    ("Angewandte Chemie International Edition", "Angew. Chem.", True),
    ("Nature Energy", "Nat. Energy", True),
    ("Journal of the American Chemical Society", "JACS", True),
    ("Energy & Environmental Science", "EES", True),
    ("Advanced Materials", "Adv. Mater.", True),
    ("Science", "", True),
    ("Nature Catalysis", "Nat. Catal.", True),
    ("Applied Catalysis B: Environmental", "Appl. Catal. B", False),
    ("Journal of Membrane Science", "J. Membr. Sci.", False),
    ("Electrochimica Acta", "Electrochim. Acta", False),
)

# 设计稿的 10 篇（标题、期刊、年份、标签、星级、有无 PDF、研究笔记）
FEATURED = (
    (
        "2025-Joule-Ni-Single-Atom-CO2RR",
        "Tuning the coordination shell of Ni single-atom sites for CO2 electroreduction",
        "Joule",
        2025,
        ["单原子", "CO2RR"],
        4,
        True,
        "N3C 的结论可直接用在第 3 章的配位论证。注意他们的对照样品 Ni 载量比实验组低约三成，"
        "引用时别用它的绝对活性比较。",
    ),
    (
        "2025-ACSCatal-ML-Descriptors-Alloy-HER",
        "Machine-learned descriptors for hydrogen evolution on dilute alloys",
        "ACS Catalysis",
        2025,
        ["析氢", "计算"],
        0,
        False,
        "",
    ),
    (
        "2025-AngewChem-Ru-Oxide-Acid-Stability",
        "Lattice strain stabilises ruthenium oxide in acidic oxygen evolution",
        "Angewandte Chemie International Edition",
        2025,
        ["析氧"],
        3,
        True,
        "应变数据和我们 XRD 结果对得上",
    ),
    (
        "2024-NatEnergy-Low-Ir-PEMWE",
        "Proton-exchange membrane water electrolysers at ultralow iridium loading",
        "Nature Energy",
        2024,
        ["水电解", "析氧"],
        5,
        True,
        "组会讲过；载量换算方法要复核",
    ),
    (
        "2024-JACS-Operando-Raman-Spinel-OER",
        "Operando Raman evidence for lattice-oxygen participation in spinel OER catalysts",
        "Journal of the American Chemical Society",
        2024,
        ["析氧", "原位表征"],
        0,
        True,
        "",
    ),
    (
        "2024-EES-Bipolar-Membrane-Water-Dissociation",
        "Interfacial catalysts that accelerate water dissociation in bipolar membranes",
        "Energy & Environmental Science",
        2024,
        ["水电解", "双极膜"],
        2,
        True,
        "",
    ),
    (
        "2023-AdvMater-Ionomer-Cryo-Tomography",
        "Ionomer distribution in fuel-cell catalyst layers resolved by cryo-tomography",
        "Advanced Materials",
        2023,
        ["膜电极"],
        3,
        True,
        "",
    ),
    (
        "2022-Science-PtCo-Intermetallic-Cathode",
        "Durable Pt–Co intermetallic cathodes for heavy-duty fuel cells",
        "Science",
        2022,
        ["燃料电池"],
        5,
        True,
        "综述引言必引",
    ),
    (
        "2023-ElectrochimActa-AEM-Ionomer-Impedance",
        "Impedance analysis of anion-exchange ionomers under humidity cycling",
        "Electrochimica Acta",
        2023,
        ["膜电极", "双极膜"],
        0,
        True,
        "",
    ),
    (
        "2022-NatCatal-Cu-Restructuring-C2",
        "Potential-driven restructuring of copper and its link to C2 selectivity",
        "Nature Catalysis",
        2022,
        ["CO2RR", "原位表征"],
        0,
        True,
        "",
    ),
)

FEATURED_SECTIONS = {
    "summary": (
        "把单原子 Ni 的配位从 N4 换成 N3C，−0.7 V 下 CO 法拉第效率升到 97%；N3C 让 *COOH "
        "吸附减弱到刚好能脱附，这是选择性提升的主因。"
    ),
    "problem_conclusion": (
        "在中性电解液里，单原子 Ni 的配位不对称能否同时提高 CO 选择性和电流密度？可以，"
        "但只在 −0.5 至 −0.8 V 的窗口内成立；更负的电位下析氢重新占上风。"
    ),
    "caveats": "稳定性只测了 20 小时；原位红外没有排除碳载体本身的贡献。",
}

WORDS_A = (
    "Operando",
    "Lattice",
    "Interfacial",
    "Single-atom",
    "Strain-engineered",
    "Defect-rich",
    "High-entropy",
    "Porous",
    "Layered",
    "Amorphous",
    "Doped",
    "Hierarchical",
)
WORDS_B = (
    "nickel",
    "iridium oxide",
    "ruthenium oxide",
    "copper",
    "cobalt spinel",
    "perovskite",
    "Pt–Co alloy",
    "carbon nitride",
    "MXene",
    "Fe–N–C",
    "bismuth",
    "molybdenum sulfide",
)
WORDS_C = (
    "catalysts for oxygen evolution",
    "electrodes for CO2 reduction",
    "membranes for water electrolysis",
    "cathodes for fuel cells",
    "interfaces in bipolar membranes",
    "sites for hydrogen evolution",
    "layers in membrane electrode assemblies",
    "anodes under acidic conditions",
)
SURNAMES = (
    "Lin",
    "Haverkamp",
    "Osei",
    "Zhou",
    "Moreau",
    "Tanaka",
    "Silva",
    "Novak",
    "Kim",
    "Rossi",
    "Okafor",
    "Berg",
    "Chen",
    "Ivanova",
    "Patel",
    "Walsh",
)
NOTES = (
    "和我们的 XAS 结果可以对照，配位数的拟合方法值得借鉴。",
    "电流密度用的是几何面积，比较时要换算成 ECSA。",
    "引言里可以引用它对稳定性机理的总结。",
    "实验条件和我们的一致，可以直接比较过电位。",
    "DFT 部分的模型过于理想，结论要谨慎使用。",
    "第 4 章的对照实验可以参考它的电位窗口设置。",
)


def _note(
    ck: str,
    title: str,
    journal: str,
    year: int,
    tags: list[str],
    rating: int,
    added: datetime,
    research: str,
    rng: random.Random,
    *,
    full_sections: bool = False,
) -> Note:
    n_auth = rng.randint(2, 9)
    authors = [f"{rng.choice(SURNAMES)} {chr(65 + rng.randint(0, 25))}." for _ in range(n_auth)]
    paper = Paper(
        citekey=ck,
        title=title,
        authors=authors,
        year=year,
        journal=journal,
        doi=f"10.5555/sample.{abs(hash(ck)) % 10**8:08d}",
        volume=str(rng.randint(5, 150)),
        issue=str(rng.randint(1, 12)),
        pages=f"{rng.randint(100, 900)}–{rng.randint(901, 1500)}",
        entry_type="article",
        type=rng.choice(["experimental", "computational", "combined"]),
        tags=tags,
        keywords=["catalyst", "electrolysis"],
        methods="配位调控；DFT",
        characterization=["XAS", "in situ ATR-IR"],
        characterization_unmapped=[],
        system="Ni–N3C / 碳载体",
        status="read",
        rating=rating or None,
        related=[],
        si_files=[],
        added=added,
    )
    if full_sections:
        sections = [
            Section(id="summary", heading="三句话总结", content=FEATURED_SECTIONS["summary"]),
            Section(
                id="problem_conclusion",
                heading="研究问题与核心结论",
                content=FEATURED_SECTIONS["problem_conclusion"],
            ),
            Section(id="caveats", heading="质疑与局限", content=FEATURED_SECTIONS["caveats"]),
        ]
    else:
        sections = [
            Section(id="summary", heading="三句话总结", content=f"虚构样例：{title} 的结论。"),
            Section(id="caveats", heading="质疑与局限", content="样本量小（虚构）。"),
        ]
    if research:
        sections.append(Section(heading=RESEARCH_NOTE_HEADING, content=research))
    return Note(paper=paper, sections=sections)


def make_sample_library(
    dest: Path, n: int = 1000, *, seed: int = 7, today: datetime | None = None
) -> Path:
    """在 dest 建一个 n 篇虚构笔记的库（覆盖示例库原有的笔记与文件）。"""
    lib = copy_small_library(dest)
    for sub in ("notes", "papers"):
        shutil.rmtree(lib / sub)
        (lib / sub).mkdir()
    rng = random.Random(seed)
    now = today or datetime.now().replace(microsecond=0)

    vocab = Vocab.load(lib / "vocab")
    for t in TAGS:
        if vocab.tag_entry(t) is None:
            vocab.add_tag(t, unreviewed=False)
    names = {j.name for j in vocab.journals}
    for name, alias, top in JOURNALS:
        if name not in names:
            abbr = "".join(w[:4] for w in name.split()[:3] if w.isalpha()) or "J"
            vocab.add_journal(name, abbr, unreviewed=False)
        entry = vocab.journal(name)
        assert entry is not None
        entry.iso_abbr = alias or None
        entry.top = top
    vocab.save()

    used: set[str] = set()
    ages = (0, 0, 1, 5, 9, 13, 21, 30, 41, 51)
    for i, (ck, title, journal, year, tags, rating, pdf, rn) in enumerate(FEATURED):
        added = now - timedelta(days=ages[i], hours=i)
        note = _note(
            ck, title, journal, year, list(tags), rating, added, rn, rng, full_sections=(i == 0)
        )
        _write(lib, note, pdf)
        used.add(ck)
    for i in range(max(0, n - len(FEATURED))):
        year = rng.randint(2012, now.year)
        title = f"{rng.choice(WORDS_A)} {rng.choice(WORDS_B)} {rng.choice(WORDS_C)}"
        jname = rng.choice(JOURNALS)[0]
        ck = f"{year}-Sample-{i:04d}-{title.split()[0].replace('–', '-')}"
        if ck in used:
            continue
        used.add(ck)
        tags = rng.sample(TAGS, rng.choice((0, 1, 1, 2, 2, 3)))
        rating = rng.choice((0, 0, 0, 1, 2, 3, 3, 4, 4, 5))
        rn = rng.choice(NOTES) if rng.random() < 0.3 else ""
        added = now - timedelta(days=60 + i // 3, minutes=i)
        _write(lib, _note(ck, title, jname, year, tags, rating, added, rn, rng), rng.random() < 0.8)
    return lib


def _write(lib: Path, note: Note, pdf: bool) -> None:
    ck = note.paper.citekey
    (lib / "notes" / f"{ck}.md").write_bytes(dump_note(note).encode("utf-8"))
    if pdf:
        (lib / "papers" / f"{ck}.pdf").write_bytes(b"%PDF-1.4\n% sample\n")
