"""x3kit desktop app: PDF -> EPUB and picture -> sleep screen, with drag and drop."""

from __future__ import annotations

import getpass
import os
import sys
import traceback
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QObject, QPointF, QRect, QSize, Qt, QThread, Signal
from PySide6.QtGui import QAction, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .. import __version__, sleep
from ..device import DEVICES, SLEEP_DIR, SLEEP_SINGLE, X3, DeviceProfile

PREVIEW_MAX = 1800  # longest side of the cached working copy used for the live preview


def pil_to_pixmap(img: Image.Image) -> QPixmap:
    img = img.convert("L")
    data = img.tobytes()
    qimg = QImage(data, img.width, img.height, img.width, QImage.Format.Format_Grayscale8)
    return QPixmap.fromImage(qimg.copy())


def find_sd_cards() -> list[Path]:
    """Mounted removable volumes (Linux desktop mount points), CrossPoint cards first."""
    user = os.environ.get("USER") or getpass.getuser()
    roots = [Path("/media") / user, Path("/run/media") / user, Path("/Volumes")]
    found = []
    for root in roots:
        try:
            found += [p for p in root.iterdir() if p.is_dir() and os.access(p, os.W_OK)]
        except OSError:
            continue
    return sorted(found, key=lambda p: (not (p / ".crosspoint").exists(), p.name.lower()))


class DropList(QListWidget):
    """List that accepts dropped files/folders with the given extensions."""

    filesDropped = Signal(list)

    def __init__(self, exts: set[str], parent=None):
        super().__init__(parent)
        self.exts = exts
        self.setAcceptDrops(True)
        self.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [Path(u.toLocalFile()) for u in e.mimeData().urls() if u.isLocalFile()]
        self.filesDropped.emit(expand(paths, self.exts))
        e.acceptProposedAction()


def expand(paths: list[Path], exts: set[str]) -> list[Path]:
    out = []
    for p in paths:
        if p.is_dir():
            out += sorted(f for f in p.iterdir() if f.suffix.lower() in exts and f.is_file())
        elif p.suffix.lower() in exts:
            out.append(p)
    return out


# ====================================================================== PDF -> EPUB

@dataclass
class PdfJob:
    path: Path
    title: str = ""
    author: str = ""


class EpubWorker(QObject):
    progress = Signal(int, int)        # file index, page fraction * 1000
    log = Signal(str)
    finished = Signal()

    def __init__(self, jobs: list[PdfJob], out_dir: Path | None, lang: str, device: DeviceProfile,
                 overwrite: bool):
        super().__init__()
        self.jobs, self.out_dir, self.lang, self.device, self.overwrite = jobs, out_dir, lang, device, overwrite

    def run(self):
        from ..pdf2epub import convert_pdf

        for i, job in enumerate(self.jobs):
            out = (self.out_dir or job.path.parent) / f"{job.path.stem}.epub"
            if out.exists() and not self.overwrite:
                self.log.emit(f"skip  {job.path.name}: {out.name} already exists")
                continue
            try:
                r = convert_pdf(job.path, out, title=job.title or None, author=job.author or None,
                                lang=self.lang, device=self.device,
                                progress=lambda d, t, i=i: self.progress.emit(i, int(1000 * d / max(t, 1))))
                self.log.emit(f"ok    {job.path.name} -> {r.path}\n      {len(r.chapters)} chapters "
                              f"(from {r.chapter_method}), {r.paragraphs} paragraphs, {r.images} images")
                for w in r.warnings:
                    self.log.emit(f"      warning: {w}")
            except Exception as exc:
                self.log.emit(f"FAIL  {job.path.name}: {exc}")
                traceback.print_exc()
        self.finished.emit()


class EpubTab(QWidget):
    def __init__(self, window: "MainWindow"):
        super().__init__()
        self.window_ = window
        self.jobs: dict[str, PdfJob] = {}
        self.thread: QThread | None = None

        self.list = DropList({".pdf"})
        self.list.filesDropped.connect(self.add_files)
        self.list.currentItemChanged.connect(self.show_job)
        hint = QLabel("Drop PDF files or folders here, or use Add.")
        hint.setStyleSheet("color: gray")

        add = QPushButton("Add PDFs…")
        add.clicked.connect(self.browse)
        remove = QPushButton("Remove")
        remove.clicked.connect(self.remove_selected)
        btns = QHBoxLayout()
        btns.addWidget(add)
        btns.addWidget(remove)
        btns.addStretch()

        left = QVBoxLayout()
        left.addWidget(hint)
        left.addWidget(self.list)
        left.addLayout(btns)

        # details
        self.title = QLineEdit()
        self.author = QLineEdit()
        self.title.textEdited.connect(lambda t: self._set("title", t))
        self.author.textEdited.connect(lambda t: self._set("author", t))
        meta = QGroupBox("Book details (selected PDF)")
        form = QFormLayout(meta)
        form.addRow("Title", self.title)
        form.addRow("Author", self.author)

        self.same_folder = QCheckBox("Save next to each PDF")
        self.same_folder.setChecked(True)
        self.out_dir = QLineEdit()
        self.out_dir.setPlaceholderText("Output folder")
        self.out_dir.setEnabled(False)
        pick = QPushButton("Browse…")
        pick.setEnabled(False)
        pick.clicked.connect(self.pick_out_dir)
        self.same_folder.toggled.connect(lambda on: (self.out_dir.setEnabled(not on), pick.setEnabled(not on)))
        out_row = QHBoxLayout()
        out_row.addWidget(self.out_dir)
        out_row.addWidget(pick)
        self.lang = QLineEdit("en")
        self.lang.setMaximumWidth(60)
        self.overwrite = QCheckBox("Overwrite existing EPUBs")

        opts = QGroupBox("Output")
        of = QFormLayout(opts)
        of.addRow(self.same_folder)
        of.addRow("Folder", out_row)
        of.addRow("Language", self.lang)
        of.addRow(self.overwrite)

        self.convert_btn = QPushButton("Convert to EPUB")
        self.convert_btn.setDefault(True)
        self.convert_btn.clicked.connect(self.convert)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setPlaceholderText(
            "Works best on text PDFs (books, articles). Scanned pages are kept as images; no OCR.")

        right = QVBoxLayout()
        right.addWidget(meta)
        right.addWidget(opts)
        right.addWidget(self.convert_btn)
        right.addWidget(self.bar)
        right.addWidget(self.log, 1)

        lw, rw = QWidget(), QWidget()
        lw.setLayout(left)
        rw.setLayout(right)
        split = QSplitter()
        split.addWidget(lw)
        split.addWidget(rw)
        split.setStretchFactor(1, 1)
        lay = QVBoxLayout(self)
        lay.addWidget(split)
        self.show_job(None)

    # -- list management
    def browse(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Add PDFs", str(Path.home()), "PDF files (*.pdf)")
        self.add_files([Path(f) for f in files])

    def add_files(self, paths: list[Path]):
        import pymupdf

        from ..pdf2epub import guess_metadata

        for p in paths:
            key = str(p.resolve())
            if key in self.jobs:
                continue
            job = PdfJob(p)
            try:
                with pymupdf.open(p) as doc:
                    job.title, author = guess_metadata(doc, p)
                    job.author = author or ""
            except Exception as exc:
                self.log.appendPlainText(f"FAIL  {p.name}: cannot open ({exc})")
                continue
            self.jobs[key] = job
            item = QListWidgetItem(p.name)
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setToolTip(str(p))
            self.list.addItem(item)
        if self.list.currentRow() < 0 and self.list.count():
            self.list.setCurrentRow(0)

    def remove_selected(self):
        for item in self.list.selectedItems():
            self.jobs.pop(item.data(Qt.ItemDataRole.UserRole), None)
            self.list.takeItem(self.list.row(item))

    def current_job(self) -> PdfJob | None:
        item = self.list.currentItem()
        return self.jobs.get(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def show_job(self, *_):
        job = self.current_job()
        for w in (self.title, self.author):
            w.setEnabled(job is not None)
        self.title.setText(job.title if job else "")
        self.author.setText(job.author if job else "")

    def _set(self, field_name: str, value: str):
        job = self.current_job()
        if job:
            setattr(job, field_name, value)

    def pick_out_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Output folder", self.out_dir.text() or str(Path.home()))
        if d:
            self.out_dir.setText(d)

    # -- conversion
    def convert(self):
        if self.thread is not None:
            return
        jobs = [self.jobs[self.list.item(i).data(Qt.ItemDataRole.UserRole)] for i in range(self.list.count())]
        if not jobs:
            QMessageBox.information(self, "x3kit", "Add some PDFs first.")
            return
        out_dir = None
        if not self.same_folder.isChecked():
            if not self.out_dir.text().strip():
                QMessageBox.information(self, "x3kit", "Choose an output folder.")
                return
            out_dir = Path(self.out_dir.text().strip())
            out_dir.mkdir(parents=True, exist_ok=True)

        self.convert_btn.setEnabled(False)
        self.bar.setRange(0, len(jobs) * 1000)
        self.bar.setValue(0)
        self.thread = QThread(self)
        self.worker = EpubWorker(jobs, out_dir, self.lang.text().strip() or "en", self.window_.device,
                                 self.overwrite.isChecked())
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.progress.connect(lambda i, frac: self.bar.setValue(i * 1000 + frac))
        self.worker.log.connect(self.log.appendPlainText)
        self.worker.finished.connect(self.done)
        self.thread.start()

    def done(self):
        self.bar.setValue(self.bar.maximum())
        self.thread.quit()
        self.thread.wait()
        self.thread = None
        self.convert_btn.setEnabled(True)
        self.log.appendPlainText("done.")


# ====================================================================== Sleep screens

@dataclass
class SleepItem:
    path: Path
    source: Image.Image                         # full-resolution original (upright)
    focus: tuple[float, float] | None = None    # per-image crop focus
    cache: dict = field(default_factory=dict)   # prepared working copies keyed by options


class Preview(QLabel):
    """Shows the processed image; drag to move the crop."""

    dragged = Signal(float, float)  # dx, dy as fractions of the preview size

    def __init__(self):
        super().__init__()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(264, 396)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setStyleSheet("background: #888;")
        self._pix: QPixmap | None = None
        self._last: QPointF | None = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def set_image(self, pix: QPixmap | None):
        self._pix = pix
        self.update()

    def paintEvent(self, e):
        super().paintEvent(e)
        if not self._pix:
            p = QPainter(self)
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Drop pictures on the list\nto preview them here")
            return
        target = self._target_rect()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform,
                        target.width() < self._pix.width())  # 1:1 or bigger stays crisp
        p.drawPixmap(target, self._pix)

    def _target_rect(self):
        size = self._pix.size()
        avail = self.size()
        if size.width() > avail.width() or size.height() > avail.height():
            size = size.scaled(avail, Qt.AspectRatioMode.KeepAspectRatio)
        x = (avail.width() - size.width()) // 2
        y = (avail.height() - size.height()) // 2
        return QRect(x, y, size.width(), size.height())

    def mousePressEvent(self, e):
        self._last = e.position()
        self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, e):
        if self._last is None or not self._pix:
            return
        r = self._target_rect()
        d = e.position() - self._last
        self._last = e.position()
        self.dragged.emit(d.x() / max(r.width(), 1), d.y() / max(r.height(), 1))

    def mouseReleaseEvent(self, e):
        self._last = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)


class SleepTab(QWidget):
    def __init__(self, window: "MainWindow"):
        super().__init__()
        self.window_ = window
        self.items: list[SleepItem] = []

        # -- list
        self.list = DropList(sleep.IMAGE_EXTS)
        self.list.setIconSize(QSize(48, 72))
        self.list.filesDropped.connect(self.add_files)
        self.list.currentRowChanged.connect(lambda _: self.refresh())
        add = QPushButton("Add pictures…")
        add.clicked.connect(self.browse)
        remove = QPushButton("Remove")
        remove.clicked.connect(self.remove_selected)
        lb = QHBoxLayout()
        lb.addWidget(add)
        lb.addWidget(remove)
        left = QVBoxLayout()
        hint = QLabel("Drop pictures or folders here.")
        hint.setStyleSheet("color: gray")
        left.addWidget(hint)
        left.addWidget(self.list)
        left.addLayout(lb)

        # -- preview
        self.preview = Preview()
        self.preview.dragged.connect(self.drag_focus)
        self.preview_note = QLabel()
        self.preview_note.setStyleSheet("color: gray")
        self.preview_note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mid = QVBoxLayout()
        mid.addWidget(self.preview, 1)
        mid.addWidget(self.preview_note)

        # -- controls
        self.mode = QComboBox()
        self.mode.addItems(["Crop to fill", "Fit with borders"])
        self.anchor = QComboBox()
        self.anchor.addItems(list(sleep.ANCHORS))
        reset = QPushButton("Reset crop")
        reset.clicked.connect(self.reset_focus)
        self.border = QComboBox()
        self.border.addItems(["white", "black"])
        self.rotate = QComboBox()
        self.rotate.addItems(["none", "auto", "cw", "ccw"])
        self.trim = QCheckBox("Trim solid borders first")
        self.levels = QComboBox()
        for lv in sleep.LEVEL_CHOICES:
            self.levels.addItem(f"{lv} grays" if lv > 2 else "2 (black & white)", lv)
        self.levels.setCurrentIndex(sleep.LEVEL_CHOICES.index(4))
        self.dither = QCheckBox("Dither")
        self.dither.setChecked(True)
        self.autocontrast = QCheckBox("Auto contrast")
        self.autocontrast.setChecked(True)
        self.gamma = QDoubleSpinBox()
        self.gamma.setRange(0.4, 2.5)
        self.gamma.setSingleStep(0.05)
        self.gamma.setValue(1.0)
        self.gamma.setToolTip(">1 darkens midtones, <1 lightens")
        self.invert = QCheckBox("Invert")

        box = QGroupBox("Picture")
        f = QFormLayout(box)
        f.addRow("Mode", self.mode)
        f.addRow("Crop anchor", self.anchor)
        f.addRow("", reset)
        f.addRow("Border", self.border)
        f.addRow("Rotate", self.rotate)
        f.addRow(self.trim)
        tone = QGroupBox("Tone")
        t = QFormLayout(tone)
        t.addRow("Levels", self.levels)
        t.addRow(self.dither)
        t.addRow(self.autocontrast)
        t.addRow("Gamma", self.gamma)
        t.addRow(self.invert)

        for w in (self.mode, self.anchor, self.border, self.rotate, self.levels):
            w.currentIndexChanged.connect(self.refresh)
        self.anchor.currentIndexChanged.connect(self.reset_focus)
        for w in (self.trim, self.dither, self.autocontrast, self.invert):
            w.toggled.connect(self.refresh)
        self.gamma.valueChanged.connect(self.refresh)

        # -- output
        self.sd = QComboBox()
        rescan = QPushButton("↻")
        rescan.setToolTip("Look for SD cards again")
        rescan.setMaximumWidth(32)
        rescan.clicked.connect(self.scan_cards)
        sd_row = QHBoxLayout()
        sd_row.addWidget(self.sd, 1)
        sd_row.addWidget(rescan)
        self.single = QCheckBox(f"Only the selected picture, as {SLEEP_SINGLE}")
        to_card = QPushButton("Write to SD card")
        to_card.clicked.connect(self.write_card)
        to_folder = QPushButton("Save to folder…")
        to_folder.clicked.connect(self.save_folder)
        out = QGroupBox("Save")
        o = QVBoxLayout(out)
        o.addLayout(sd_row)
        o.addWidget(self.single)
        o.addWidget(to_card)
        o.addWidget(to_folder)
        note = QLabel(f"Cards get pictures in /{SLEEP_DIR}/ (one shown at random).\n"
                      "On the X3: Settings → Sleep Screen → Custom.")
        note.setStyleSheet("color: gray")
        note.setWordWrap(True)
        o.addWidget(note)

        right = QVBoxLayout()
        right.addWidget(box)
        right.addWidget(tone)
        right.addWidget(out)
        right.addStretch()

        lw, mw, rw = QWidget(), QWidget(), QWidget()
        lw.setLayout(left)
        mw.setLayout(mid)
        rw.setLayout(right)
        split = QSplitter()
        for w in (lw, mw, rw):
            split.addWidget(w)
        split.setStretchFactor(1, 1)
        split.setSizes([220, 560, 280])
        lay = QVBoxLayout(self)
        lay.addWidget(split)
        self.scan_cards()
        self.refresh()

    # -- options
    def options(self, item: SleepItem | None = None) -> sleep.SleepOptions:
        return sleep.SleepOptions(
            mode="crop" if self.mode.currentIndex() == 0 else "fit",
            anchor=self.anchor.currentText(),
            focus=item.focus if item else None,
            border=self.border.currentText(),
            rotate=self.rotate.currentText(),
            autocontrast=self.autocontrast.isChecked(),
            gamma=self.gamma.value(),
            levels=self.levels.currentData(),
            dither=self.dither.isChecked(),
            invert=self.invert.isChecked(),
            trim=self.trim.isChecked(),
        )

    def current(self) -> SleepItem | None:
        row = self.list.currentRow()
        return self.items[row] if 0 <= row < len(self.items) else None

    def working_copy(self, item: SleepItem, opts: sleep.SleepOptions) -> Image.Image:
        """Prepared (gray/trimmed/rotated) and downscaled copy, cached per option set."""
        key = (opts.mode == "fit" and opts.border, opts.trim, opts.rotate)
        if key not in item.cache:
            img = sleep.prepare(item.source, opts)
            img.thumbnail((PREVIEW_MAX, PREVIEW_MAX), Image.Resampling.LANCZOS)
            item.cache = {key: img}
        return item.cache[key]

    # -- list
    def browse(self):
        exts = " ".join(f"*{e}" for e in sorted(sleep.IMAGE_EXTS))
        files, _ = QFileDialog.getOpenFileNames(self, "Add pictures", str(Path.home() / "Pictures"),
                                                f"Images ({exts})")
        self.add_files([Path(f) for f in files])

    def add_files(self, paths: list[Path]):
        for p in paths:
            try:
                img = sleep.load_image(p)
            except Exception as exc:
                QMessageBox.warning(self, "x3kit", f"Cannot open {p.name}:\n{exc}")
                continue
            self.items.append(SleepItem(p, img))
            thumb = img.copy()
            thumb.thumbnail((96, 144))
            it = QListWidgetItem(QIcon(pil_to_pixmap(thumb)), p.name)
            it.setToolTip(str(p))
            self.list.addItem(it)
        if self.list.currentRow() < 0 and self.items:
            self.list.setCurrentRow(0)

    def remove_selected(self):
        rows = sorted((self.list.row(i) for i in self.list.selectedItems()), reverse=True)
        for r in rows:
            self.list.takeItem(r)
            del self.items[r]
        self.refresh()

    # -- preview
    def refresh(self, *_):
        item = self.current()
        if item is None:
            self.preview.set_image(None)
            self.preview_note.setText("")
            return
        opts = self.options(item)
        device = self.window_.device
        out = sleep.finish(self.working_copy(item, opts).copy(), device, opts)
        self.preview.set_image(pil_to_pixmap(out))
        w, h = item.source.size
        drag = "  ·  drag the preview to move the crop" if opts.mode == "crop" else ""
        self.preview_note.setText(f"{item.path.name}  {w}×{h} → {device.width}×{device.height}{drag}")

    def drag_focus(self, dx: float, dy: float):
        item = self.current()
        if item is None or self.mode.currentIndex() != 0:
            return
        opts = self.options(item)
        src = self.working_copy(item, opts)
        cw, ch = sleep.crop_size(src.size, self.window_.device)
        fx, fy = opts.centering()
        # moving the picture right means looking further left
        if src.width - cw > 1:
            fx -= dx * cw / (src.width - cw)
        if src.height - ch > 1:
            fy -= dy * ch / (src.height - ch)
        item.focus = (min(max(fx, 0.0), 1.0), min(max(fy, 0.0), 1.0))
        self.refresh()

    def reset_focus(self, *_):
        item = self.current()
        if item:
            item.focus = None
            self.refresh()

    # -- output
    def scan_cards(self):
        self.sd.clear()
        cards = find_sd_cards()
        for c in cards:
            label = f"{c}  (CrossPoint)" if (c / ".crosspoint").exists() else str(c)
            self.sd.addItem(label, str(c))
        if not cards:
            self.sd.addItem("No SD card found — insert one and press ↻", None)

    def _write(self, out_dir: Path, single: bool) -> list[Path]:
        device = self.window_.device
        targets = [self.current()] if single else self.items
        written = []
        for item in targets:
            if item is None:
                continue
            dest = out_dir / SLEEP_SINGLE if single else sleep.unique_path(out_dir, item.path.stem)
            out_dir.mkdir(parents=True, exist_ok=True)
            written.append(sleep.save_bmp(sleep.render(item.source, device, self.options(item)), dest, device))
        return written

    def write_card(self):
        card = self.sd.currentData()
        if not card:
            QMessageBox.information(self, "x3kit", "No SD card selected.")
            return
        if not self.items:
            QMessageBox.information(self, "x3kit", "Add some pictures first.")
            return
        single = self.single.isChecked()
        root = Path(card)
        try:
            written = self._write(root if single else root / SLEEP_DIR, single)
        except Exception as exc:
            QMessageBox.critical(self, "x3kit", f"Writing to the card failed:\n{exc}")
            return
        QMessageBox.information(
            self, "x3kit",
            f"Wrote {len(written)} picture(s) to {written[0].parent if written else root}.\n\n"
            "Eject the card before removing it, then on the X3 choose\nSettings → Sleep Screen → Custom.")

    def save_folder(self):
        if not self.items:
            QMessageBox.information(self, "x3kit", "Add some pictures first.")
            return
        d = QFileDialog.getExistingDirectory(self, "Save sleep screens to", str(Path.home()))
        if not d:
            return
        try:
            written = self._write(Path(d), self.single.isChecked())
        except Exception as exc:
            QMessageBox.critical(self, "x3kit", f"Saving failed:\n{exc}")
            return
        QMessageBox.information(self, "x3kit", f"Saved {len(written)} BMP file(s) to {d}.")


# ====================================================================== window

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"x3kit {__version__} — Xteink tools")
        self.device: DeviceProfile = X3
        tabs = QTabWidget()
        self.epub_tab = EpubTab(self)
        self.sleep_tab = SleepTab(self)
        tabs.addTab(self.epub_tab, "PDF → EPUB")
        tabs.addTab(self.sleep_tab, "Sleep screens")
        self.setCentralWidget(tabs)

        bar = self.addToolBar("Device")
        bar.setMovable(False)
        bar.addWidget(QLabel(" Device: "))
        self.device_box = QComboBox()
        for key, dev in DEVICES.items():
            self.device_box.addItem(f"{dev.name} ({dev.width}×{dev.height})", key)
        self.device_box.currentIndexChanged.connect(self.set_device)
        bar.addWidget(self.device_box)
        quit_ = QAction("Quit", self)
        quit_.setShortcut("Ctrl+Q")
        quit_.triggered.connect(self.close)
        self.addAction(quit_)
        self.resize(1100, 760)

    def set_device(self, _):
        self.device = DEVICES[self.device_box.currentData()]
        self.sleep_tab.refresh()

    def closeEvent(self, e):
        if self.epub_tab.thread is not None:
            QMessageBox.information(self, "x3kit", "Wait for the conversion to finish.")
            e.ignore()
            return
        super().closeEvent(e)


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("x3kit")
    win = MainWindow()
    win.show()
    files = [Path(a) for a in sys.argv[1:]]
    if files:
        win.epub_tab.add_files(expand(files, {".pdf"}))
        win.sleep_tab.add_files(expand(files, sleep.IMAGE_EXTS))
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
