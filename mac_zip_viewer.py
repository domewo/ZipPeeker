import sys
import zipfile
import os
import tempfile
import fitz  # PyMuPDF
import markdown

from PyQt6.QtWidgets import (QApplication, QWidget, QVBoxLayout, QHBoxLayout, QTreeWidget, QTreeWidgetItem,
                                 QPushButton, QLabel, QFileDialog, QMessageBox, QTextEdit, QSplitter, QTabWidget,
                                 QGraphicsView, QGraphicsScene, QGraphicsPixmapItem, QStackedWidget,
                                 QSlider, QFrame, QComboBox, QAbstractItemView, QLineEdit, QMenu, QInputDialog)
from PyQt6.QtGui import QPixmap, QImage, QPainter, QTransform, QShortcut, QKeySequence
from PyQt6.QtCore import Qt, QUrl, QEvent, QTimer
from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
from PyQt6.QtMultimediaWidgets import QVideoWidget
from PyQt6.QtWebEngineWidgets import QWebEngineView

class SortableTreeItem(QTreeWidgetItem):
    def __lt__(self, other):
        column = self.treeWidget().sortColumn()
        if column == 1:
            return self.data(1, Qt.ItemDataRole.UserRole) < other.data(1, Qt.ItemDataRole.UserRole)
        return super().__lt__(other)

class ImageZoomableView(QGraphicsView):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.scene = QGraphicsScene(self)
        self.setScene(self.scene)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    def add_pixmap(self, pixmap):
        self.scene.clear()
        item = QGraphicsPixmapItem(pixmap)
        self.scene.addItem(item)
    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            f = 1.15 if event.angleDelta().y() > 0 else 1/1.15
            self.scale(f, f)
        else: super().wheelEvent(event)
    def viewportEvent(self, event):
        if event.type() == QEvent.Type.NativeGesture and event.gestureType() == Qt.NativeGestureType.ZoomNativeGesture:
            f = 1.0 + event.value()
            self.scale(f, f)
            return True
        return super().viewportEvent(event)

class PdfPreviewWidget(QGraphicsView):
    def __init__(self, doc, parent=None):
        super().__init__(parent)
        self.doc, self.scene = doc, QGraphicsScene(self)
        self.setScene(self.scene)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.current_scale, self.retina_scale, self.page_items = 1.0, self.devicePixelRatioF(), []
        self.init_pages()
        QTimer.singleShot(0, lambda: self.update_rasterization())

    def init_pages(self):
        y = 0
        for i in range(len(self.doc)):
            p = self.doc.load_page(i)
            w, h = p.rect.width, p.rect.height
            img = QImage(int(w * self.retina_scale), int(h * self.retina_scale), QImage.Format.Format_RGB888)
            img.fill(Qt.GlobalColor.white)
            item = QGraphicsPixmapItem(QPixmap.fromImage(img))
            item.setScale(1.0 / self.retina_scale)
            item.setPos(0, y)
            item.rendered_scale = 0.0
            self.scene.addItem(item)
            self.page_items.append(item)
            y += h + 20
        self.scene.setSceneRect(self.scene.itemsBoundingRect())

    def update_rasterization(self):
        v_rect = self.mapToScene(self.viewport().rect()).boundingRect()
        t_scale = self.retina_scale * self.current_scale
        matrix = fitz.Matrix(min(t_scale, 6.0), min(t_scale, 6.0))
        for i, item in enumerate(self.page_items):
            if v_rect.intersects(item.sceneBoundingRect()) and item.rendered_scale < t_scale - 0.01:
                pix = self.doc.load_page(i).get_pixmap(matrix=matrix, alpha=False)
                qimg = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format.Format_RGB888)
                item.setPixmap(QPixmap.fromImage(qimg))
                item.setScale(1.0 / (matrix.a))
                item.rendered_scale = t_scale

    def scrollContentsBy(self, dx, dy):
        super().scrollContentsBy(dx, dy)
        QTimer.singleShot(100, self.update_rasterization)

    def wheelEvent(self, e):
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.current_scale *= (1.15 if e.angleDelta().y() > 0 else 1/1.15)
            self.update_rasterization()
            self.setTransform(QTransform().scale(self.current_scale, self.current_scale))
        else: super().wheelEvent(e)

    def viewportEvent(self, event):
        if event.type() == QEvent.Type.NativeGesture and event.gestureType() == Qt.NativeGestureType.ZoomNativeGesture:
            self.current_scale *= (1.0 + event.value())
            self.update_rasterization()
            self.setTransform(QTransform().scale(self.current_scale, self.current_scale))
            return True
        return super().viewportEvent(event)


class ZipViewer(QWidget):
    def __init__(self):
        super().__init__()
        self.current_zip = None
        self.zip_password = None
        self.temp_dir = tempfile.gettempdir()
        self.active_players = {}
        self.initUI()
        self.initShortcuts()

    def initUI(self):
        self.setWindowTitle('ZipPeeker')
        self.resize(1200, 850)
        self.setAcceptDrops(True)
        main_layout = QVBoxLayout(self)

        top_bar = QHBoxLayout()
        self.open_btn = QPushButton(" ⌘O ZIPを開く ")
        self.open_btn.clicked.connect(self.open_file_dialog)
        
        self.search_bar = QLineEdit()
        self.search_bar.setPlaceholderText("🔍 ファイルを検索...")
        self.search_bar.textChanged.connect(self.filter_tree)
        
        top_bar.addWidget(self.open_btn)
        top_bar.addWidget(self.search_bar)
        main_layout.addLayout(top_bar)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        
        self.tree_widget = QTreeWidget()
        self.tree_widget.setColumnCount(2)
        self.tree_widget.setHeaderLabels(['名前', 'サイズ'])
        self.tree_widget.setColumnWidth(0, 350)
        self.tree_widget.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree_widget.setSortingEnabled(True)
        self.tree_widget.itemDoubleClicked.connect(self.add_preview_tab)
        
        self.tree_widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree_widget.customContextMenuRequested.connect(self.show_context_menu)
        
        self.splitter.addWidget(self.tree_widget)

        self.right_stacked = QStackedWidget()
        self.welcome = QLabel("ZIPをドロップして開始")
        self.welcome.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.right_stacked.addWidget(self.welcome)
        
        self.tab_widget = QTabWidget()
        self.tab_widget.setTabsClosable(True)
        self.tab_widget.tabCloseRequested.connect(self.close_tab)
        self.right_stacked.addWidget(self.tab_widget)
        
        self.splitter.addWidget(self.right_stacked)
        self.splitter.setSizes([450, 750])
        main_layout.addWidget(self.splitter)
        self.setLayout(main_layout)

    def initShortcuts(self):
        QShortcut(QKeySequence("Ctrl+W"), self, self.close_current_tab)
        QShortcut(QKeySequence("Ctrl+O"), self, self.open_file_dialog)

    def get_icon(self, filename, is_dir):
        if is_dir: return self.style().standardIcon(QApplication.style().StandardPixmap.SP_DirIcon)
        ext = os.path.splitext(filename)[1].lower()
        if ext == '.pdf': return self.style().standardIcon(QApplication.style().StandardPixmap.SP_FileIcon)
        if ext in ['.png', '.jpg', '.jpeg', '.gif']: return self.style().standardIcon(QApplication.style().StandardPixmap.SP_FileIcon)
        if ext in ['.mp3', '.wav', '.m4a']: return self.style().standardIcon(QApplication.style().StandardPixmap.SP_MediaVolume)
        if ext in ['.mp4', '.mov']: return self.style().standardIcon(QApplication.style().StandardPixmap.SP_MediaPlay)
        return self.style().standardIcon(QApplication.style().StandardPixmap.SP_FileIcon)

    def decode_zip_filename(self, filename):
        try:
            raw = filename.encode('cp437')
            try: dec = raw.decode('utf-8')
            except: dec = raw.decode('cp932')
        except: dec = filename
        return dec.replace('\\', '/')

    def format_size(self, size_bytes):
        if size_bytes == 0: return ""
        for unit in ['B', 'KB', 'MB', 'GB']:
            if size_bytes < 1024:
                return f"{size_bytes:.1f} {unit}"
            size_bytes /= 1024
        return f"{size_bytes:.1f} TB"

    def filter_tree(self, text):
        def _filter(item):
            match = text.lower() in item.text(0).lower()
            any_child_match = False
            for i in range(item.childCount()):
                if _filter(item.child(i)): any_child_match = True
            item.setHidden(not (match or any_child_match))
            if match or any_child_match:
                if item.parent(): item.parent().setExpanded(True)
            return match or any_child_match
        for i in range(self.tree_widget.topLevelItemCount()):
            _filter(self.tree_widget.topLevelItem(i))

    def show_context_menu(self, pos):
        selected_items = self.tree_widget.selectedItems()
        if not selected_items: return
        
        menu = QMenu()
        open_act = menu.addAction("プレビューで開く")
        ext_act = menu.addAction("選択した項目を取り出す")
        action = menu.exec(self.tree_widget.viewport().mapToGlobal(pos))
        
        if action == open_act:
            for item in selected_items: self.add_preview_tab(item, 0)
        elif action == ext_act:
            self.extract_item()

    def close_current_tab(self):
        self.close_tab(self.tab_widget.currentIndex())

    def close_tab(self, index):
        if index < 0: return
        if index in self.active_players:
            self.active_players[index].stop()
            del self.active_players[index]
        self.tab_widget.removeTab(index)
        if self.tab_widget.count() == 0: self.right_stacked.setCurrentIndex(0)

    def get_zip_file(self):
        zf = zipfile.ZipFile(self.current_zip, 'r')
        if self.zip_password: zf.setpassword(self.zip_password)
        return zf

    def add_preview_tab(self, item, col):
        t_orig = item.data(0, Qt.ItemDataRole.UserRole)
        t_dec = item.data(0, Qt.ItemDataRole.UserRole + 1)
        if not t_orig or t_orig.endswith('/'): return
        
        for i in range(self.tab_widget.count()):
            if self.tab_widget.tabToolTip(i) == t_dec:
                self.tab_widget.setCurrentIndex(i); return

        if self.tab_widget.count() >= 10: return
        if self.tab_widget.count() == 0: self.right_stacked.setCurrentIndex(1)

        pw = QWidget(); layout = QVBoxLayout(pw); layout.setContentsMargins(0,0,0,0)
        ext = os.path.splitext(t_orig)[1].lower()

        try:
            with self.get_zip_file() as zf:
                try: data = zf.read(t_orig)
                except RuntimeError:
                    p, ok = QInputDialog.getText(self, "パスワード", "このZIPは保護されています:", QLineEdit.EchoMode.Password)
                    if ok:
                        self.zip_password = p.encode()
                        zf.setpassword(self.zip_password)
                        data = zf.read(t_orig)
                    else: return

                if ext == '.pdf': layout.addWidget(PdfPreviewWidget(fitz.open("pdf", data)))
                elif ext in ['.png', '.jpg', '.jpeg', '.gif']:
                    px = QPixmap(); px.loadFromData(data)
                    v = ImageZoomableView(); v.add_pixmap(px); v.fitInView(v.scene.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)
                    layout.addWidget(v)
                elif ext in ['.mp4', '.mov', '.mp3', '.wav', '.m4a']:
                    self.create_media_preview(layout, t_orig, ext, os.path.basename(t_dec))
                else: self.create_text_preview(layout, data, ext)
        except Exception as e: layout.addWidget(QLabel(f"エラー: {e}"))

        idx = self.tab_widget.addTab(pw, os.path.basename(t_dec))
        self.tab_widget.setTabToolTip(idx, t_dec)
        self.tab_widget.setCurrentIndex(idx)

    def create_text_preview(self, layout, data, ext):
        try: txt = data.decode('utf-8')
        except: 
            try: txt = data.decode('cp932')
            except: txt = "表示不可"
            
        if ext in ['.md', '.html', '.htm']:
            web = QWebEngineView()
            if ext == '.md':
                txt = txt.replace('\r\n', '\n').replace('\r', '\n')
                body = markdown.markdown(txt, extensions=['extra', 'sane_lists'])
                styled_html = f"""
                <html><head><style>
                    body {{ font-family: sans-serif; line-height: 1.6; padding: 15px; background: white; color: #333; }}
                    code {{ background: #f4f4f4; padding: 2px 5px; border-radius: 3px; }}
                    pre {{ background: #f4f4f4; padding: 10px; border-radius: 5px; overflow-x: auto; }}
                    table {{ border-collapse: collapse; width: 100%; }}
                    th, td {{ border: 1px solid #ddd; padding: 8px; }}
                    ul, ol {{ padding-left: 20px; }}
                </style></head><body>{body}</body></html>
                """
                web.setHtml(styled_html)
            else: web.setHtml(txt)
            layout.addWidget(web)
        else:
            e = QTextEdit(); e.setPlainText(txt); e.setReadOnly(True)
            e.setStyleSheet("background:white; color:#333;"); layout.addWidget(e)

    def create_media_preview(self, layout, t_orig, ext, name):
        tmp = os.path.join(self.temp_dir, f"tmp_{os.getpid()}_{ext}")
        with self.get_zip_file() as zf:
            with open(tmp, 'wb') as f: f.write(zf.read(t_orig))
        player = QMediaPlayer(); audio = QAudioOutput(); audio.setVolume(0.5); player.setAudioOutput(audio)
        player.setSource(QUrl.fromLocalFile(tmp))
        if ext in ['.mp4', '.mov']:
            v = QVideoWidget(); player.setVideoOutput(v); layout.addWidget(v, stretch=1)
        else:
            f = QFrame(); f.setStyleSheet("background:black; border-radius:15px;")
            l = QVBoxLayout(f); l.addStretch()
            icon = QLabel("🎵"); icon.setStyleSheet("font-size:100px; color:white;"); icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
            txt = QLabel(name); txt.setStyleSheet("font-size:20px; color:white;"); txt.setAlignment(Qt.AlignmentFlag.AlignCenter)
            l.addWidget(icon); l.addWidget(txt); l.addStretch(); layout.addWidget(f, stretch=1)
        
        c = QWidget(); cl = QVBoxLayout(c)
        sl = QHBoxLayout(); cur = QLabel("00:00"); tot = QLabel("00:00"); s = QSlider(Qt.Orientation.Horizontal)
        sl.addWidget(cur); sl.addWidget(s); sl.addWidget(tot); cl.addLayout(sl)
        bl = QHBoxLayout(); play = QPushButton("▶ 再生"); reset = QPushButton("⏮"); vol = QSlider(Qt.Orientation.Horizontal)
        vol.setRange(0, 100); vol.setValue(50); vol.setFixedWidth(80)
        speed = QComboBox(); speed.addItems(["1.0x","1.2x","1.5x","2.0x"]); speed.setCurrentText("1.0x")
        bl.addWidget(reset); bl.addWidget(play); bl.addStretch(); bl.addWidget(QLabel("速度:")); bl.addWidget(speed); bl.addWidget(QLabel("🔊")); bl.addWidget(vol)
        cl.addLayout(bl); layout.addWidget(c)
        
        player.positionChanged.connect(lambda p: (s.setValue(p), cur.setText(f"{p//60000:02d}:{(p//1000)%60:02d}")) if not s.isSliderDown() else None)
        player.durationChanged.connect(lambda d: (s.setRange(0, d), tot.setText(f"{d//60000:02d}:{(d//1000)%60:02d}")))
        s.sliderMoved.connect(player.setPosition)
        play.clicked.connect(lambda: player.pause() if player.playbackState()==QMediaPlayer.PlaybackState.PlayingState else player.play())
        player.playbackStateChanged.connect(lambda st: play.setText("⏸" if st==QMediaPlayer.PlaybackState.PlayingState else "▶ 再生"))
        reset.clicked.connect(lambda: (player.setPosition(0), player.play()))
        vol.valueChanged.connect(lambda v: audio.setVolume(v/100))
        speed.currentTextChanged.connect(lambda t: player.setPlaybackRate(float(t.replace('x',''))))
        self.active_players[self.tab_widget.count()] = player

    def load_zip(self, path):
        self.current_zip, self.zip_password = path, None
        self.tree_widget.clear()
        while self.tab_widget.count(): self.tab_widget.removeTab(0)
        self.right_stacked.setCurrentIndex(0)
        try:
            with zipfile.ZipFile(path, 'r') as zf:
                nodes = {}
                for info in zf.infolist():
                    dec = self.decode_zip_filename(info.filename)
                    orig_norm = info.filename.replace('\\', '/')
                    
                    if dec.startswith('__MACOSX') or '/.' in dec or dec.startswith('.'): continue
                    
                    parts_orig = [p for p in orig_norm.split('/') if p]
                    parts_dec = [p for p in dec.split('/') if p]
                    if not parts_dec: continue
                    parent = self.tree_widget
                    curr_orig, curr_dec = "", ""
                    for i in range(len(parts_dec)):
                        curr_orig += parts_orig[i] + "/"
                        curr_dec += parts_dec[i] + "/"
                        is_f = (i == len(parts_dec)-1) and not orig_norm.endswith('/')
                        key = curr_dec if not is_f else dec
                        
                        if key not in nodes:
                            sz = self.format_size(info.file_size) if is_f else ""
                            item = SortableTreeItem([parts_dec[i], sz])
                            item.setIcon(0, self.get_icon(dec, not is_f))
                            
                            item.setData(0, Qt.ItemDataRole.UserRole, orig_norm if is_f else curr_orig)
                            item.setData(0, Qt.ItemDataRole.UserRole + 1, dec if is_f else curr_dec)
                            item.setData(1, Qt.ItemDataRole.UserRole, info.file_size if is_f else -1)
                            
                            if isinstance(parent, QTreeWidget): parent.addTopLevelItem(item)
                            else: parent.addChild(item)
                            nodes[key] = item
                        parent = nodes[key]
            self.tree_widget.expandToDepth(0)
        except: QMessageBox.warning(self, "エラー", "読み込み失敗")

    def open_file_dialog(self):
        p, _ = QFileDialog.getOpenFileName(self, "ZIP選択", "", "ZIP (*.zip)")
        if p: self.load_zip(p)
    def dragEnterEvent(self, e): e.accept() if e.mimeData().hasUrls() else e.ignore()
    def dropEvent(self, e): self.load_zip(e.mimeData().urls()[0].toLocalFile())
    
    def extract_item(self):
        items = self.tree_widget.selectedItems()
        if not items: return
        target_dir = QFileDialog.getExistingDirectory(self, "保存先")
        if not target_dir: return
        try:
            with self.get_zip_file() as zf:
                for item in items:
                    orig_prefix = item.data(0, Qt.ItemDataRole.UserRole)
                    for m in zf.infolist():
                        norm_m_name = m.filename.replace('\\', '/')
                        if not norm_m_name.startswith(orig_prefix): continue
                        
                        dec_name = self.decode_zip_filename(m.filename)
                        dest = os.path.join(target_dir, dec_name)
                        
                        if m.is_dir() or m.filename.endswith('/') or m.filename.endswith('\\'):
                            os.makedirs(dest, exist_ok=True)
                        else:
                            os.makedirs(os.path.dirname(dest), exist_ok=True)
                            with open(dest, 'wb') as f: f.write(zf.read(m.filename))
            QMessageBox.information(self, "成功", f"選択した {len(items)} 個の項目を抽出しました！")
        except Exception as e: QMessageBox.critical(self, "エラー", str(e))

if __name__ == '__main__':
    app = QApplication(sys.argv)
    v = ZipViewer(); v.show(); sys.exit(app.exec())