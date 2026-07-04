# 修复模块路径，解决 No module named 'core'
import sys
import os
current_file_dir = os.path.dirname(os.path.abspath(__file__))
project_root = os.path.join(current_file_dir, "../../")
sys.path.append(os.path.normpath(project_root))

import cv2
import datetime
import socket
from PySide6.QtWidgets import (
    QDialog, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QMessageBox, QTableWidget, QTableWidgetItem,
    QHeaderView, QSplitter, QGridLayout, QFileDialog, QSlider
)
from PySide6.QtGui import QImage, QPixmap, QColor
from PySide6.QtCore import QTimer, Qt, Signal

from core.crack_detector import detect_image
from reportlab.lib.pagesizes import A4
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Image, PageBreak
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

# ====================== 小车TCP客户端（优化：增加重连限制、异常防护） ======================
class CarTCPClient:
    def __init__(self, ip="192.168.1.1", port=2001):
        self.ip = ip
        self.port = port
        self.sock = None
        self.retry_count = 0
        self.max_retry = 2  # 最大重连次数，防止无限重连阻塞
        self.connect()

    def connect(self):
        # 超过重连次数不再尝试
        if self.retry_count >= self.max_retry:
            return
        try:
            if self.sock:
                self.sock.close()
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.sock.settimeout(1.0)  # 超时1秒，防止卡死
            self.sock.connect((self.ip, self.port))
            self.retry_count = 0
        except Exception as e:
            print(f"小车连接异常: {e}")
            self.sock = None
            self.retry_count += 1

    def send(self, cmd):
        # 无连接则尝试重连
        if not self.sock:
            self.connect()
        if not self.sock:
            return
        try:
            self.sock.sendall(f"ON{cmd}".encode())
        except Exception:
            # 发送失败直接断开，下次再重连
            if self.sock:
                self.sock.close()
                self.sock = None

# ====================== 主界面（全优化版，无线程死循环） ======================
class WorkOrderDetailPage(QDialog):
    order_status_changed = Signal(int, str, str, str, str)

    def __init__(self, order_data):
        super().__init__()
        self.setFocusPolicy(Qt.StrongFocus)

        # 工单数据
        self.order = order_data
        self.order_id = order_data[0]
        self.order_title = order_data[1]
        self.order_create_time = order_data[5]
        self.user_name = order_data[3]
        self.current_status = order_data[4]

        # 图像&检测变量
        self.current_frame = None
        self.draw_frame = None
        self.ai_running = False
        self.detect_records = []

        # 小车与云台
        self.car = CarTCPClient()
        self.last_lr = 90
        self.last_ud = 0

        # ========== 运动控制定时器（替代死循环线程，核心防死机） ==========
        self.move_timer = QTimer()
        self.move_timer.setInterval(80)  # 指令发送间隔，可调快慢
        self.move_timer.timeout.connect(self._send_move_cmd)
        self.current_move_cmd = ""

        # 摄像头定时器
        self.cap = None
        self.frame_timer = QTimer()
        self.frame_timer.setInterval(30)
        self.frame_timer.timeout.connect(self.update_frame)

        # 报告路径
        self.generated_pdf_path = "—"

        # 窗口基础设置
        self.setWindowTitle(f"AI裂缝检测 - 工单 {self.order_id}")
        self.resize(1200, 750)
        self.init_ui()

    # 发送运动指令（定时器回调）
    def _send_move_cmd(self):
        if self.current_move_cmd:
            self.car.send(self.current_move_cmd)

    # 开始连续运动
    def start_continuous_move(self, cmd):
        # 防重复启动
        if self.current_move_cmd == cmd and self.move_timer.isActive():
            return
        self.current_move_cmd = cmd
        self.move_timer.start()

    # 停止所有运动
    def stop_all_move(self):
        self.move_timer.stop()
        self.current_move_cmd = ""
        self.car.send("E")  # 发送停止指令

    # ========== 键盘事件优化：WASD 单击走一点、长按连续走，过滤系统重复按键 ==========
    def keyPressEvent(self, event):
        # 过滤系统自动重复按键（长按产生的连续事件）
        if not event.isAutoRepeat():
            if event.key() == Qt.Key_W:
                self.start_continuous_move("A")
            elif event.key() == Qt.Key_S:
                self.start_continuous_move("B")
            elif event.key() == Qt.Key_A:
                self.start_continuous_move("C")
            elif event.key() == Qt.Key_D:
                self.start_continuous_move("D")
            elif event.key() == Qt.Key_Space:
                self.stop_all_move()

        # 云台按键保持原有逻辑
        if event.key() == Qt.Key_Up:
            self.car.send("K")
        elif event.key() == Qt.Key_Down:
            self.car.send("J")
        elif event.key() == Qt.Key_Left:
            self.car.send("I")
        elif event.key() == Qt.Key_Right:
            self.car.send("L")

        super().keyPressEvent(event)

    # 键盘松开：WASD 松开立即停止
    def keyReleaseEvent(self, event):
        if not event.isAutoRepeat():
            if event.key() in (Qt.Key_W, Qt.Key_S, Qt.Key_A, Qt.Key_D):
                self.stop_all_move()
        super().keyReleaseEvent(event)

    def init_ui(self):
        self.setStyleSheet("""
            QDialog { background-color:#fff; }
            QLabel { font-size:14px; font-weight:bold; color:#222; }
            QPushButton { font-weight:bold; border-radius:6px; padding:10px 18px; border:none; color:white; font-size:13px; }
            QPushButton#start { background-color:#2563eb; }
            QPushButton#stop { background-color:#ea580c; }
            QPushButton#pdf { background-color:#059669; }
            QPushButton#closeDetect { background-color:#ff672f; }
            QPushButton#complete { background-color:#7c3aed; }
            QPushButton#close { background-color:#f1f5f9; color:#333; }
            QSlider { min-height:15px; }
        """)
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(20,20,20,20)
        main_layout.setSpacing(14)

        self.top_label = QLabel()
        self.update_top_label()
        main_layout.addWidget(self.top_label)

        splitter = QSplitter(Qt.Horizontal)
        left = QWidget()
        vbox = QVBoxLayout(left)
        vbox.addWidget(QLabel("📹 小车实时摄像头"))
        self.video_label = QLabel("点击打开摄像头")
        self.video_label.setAlignment(Qt.AlignCenter)
        self.video_label.setStyleSheet("background:#f9fafb; border:2px dashed #ccc; border-radius:8px;")
        self.video_label.setMinimumSize(640, 480)
        vbox.addWidget(self.video_label)
        splitter.addWidget(left)

        right = QWidget()
        rbox = QVBoxLayout(right)
        rbox.addWidget(QLabel("📊 检测记录"))
        self.log_table = QTableWidget()
        self.log_table.setColumnCount(4)
        self.log_table.setHorizontalHeaderLabels(["时间", "类型", "置信度", "状态"])
        self.log_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        rbox.addWidget(self.log_table)

        rbox.addWidget(QLabel("🚗 小车运动控制"))
        car_frame = QWidget()
        car_frame.setStyleSheet("background:#f3f4f6; border-radius:8px; padding:8px;")
        car_grid = QGridLayout(car_frame)
        car_grid.setSpacing(8)
        btn_style = "background:#4b5563; min-height:40px;"

        btn_up = QPushButton("前进 ▲")
        btn_up.setStyleSheet(btn_style)
        btn_down = QPushButton("后退 ▼")
        btn_down.setStyleSheet(btn_style)
        btn_left = QPushButton("◀ 左转")
        btn_left.setStyleSheet(btn_style)
        btn_right = QPushButton("右转 ▶")
        btn_right.setStyleSheet(btn_style)
        btn_stop = QPushButton("🛑 停止")
        btn_stop.setStyleSheet("background:#dc2626; min-height:40px;")

        # 界面按钮：按下连续走、松开停止（基于定时器，无线程）
        btn_up.pressed.connect(lambda: self.start_continuous_move("A"))
        btn_up.released.connect(self.stop_all_move)
        btn_down.pressed.connect(lambda: self.start_continuous_move("B"))
        btn_down.released.connect(self.stop_all_move)
        btn_left.pressed.connect(lambda: self.start_continuous_move("C"))
        btn_left.released.connect(self.stop_all_move)
        btn_right.pressed.connect(lambda: self.start_continuous_move("D"))
        btn_right.released.connect(self.stop_all_move)
        btn_stop.clicked.connect(self.stop_all_move)

        car_grid.addWidget(btn_up, 0, 1)
        car_grid.addWidget(btn_left, 1, 0)
        car_grid.addWidget(btn_stop, 1, 1)
        car_grid.addWidget(btn_right, 1, 2)
        car_grid.addWidget(btn_down, 2, 1)
        rbox.addWidget(car_frame)

        rbox.addWidget(QLabel("📹 摄像头云台控制"))
        servo_frame = QWidget()
        servo_layout = QVBoxLayout(servo_frame)
        self.slider_lr = QSlider(Qt.Horizontal)
        self.slider_lr.setRange(0, 180)
        self.slider_lr.setValue(90)
        self.slider_lr.valueChanged.connect(self.servo_lr)
        self.slider_ud = QSlider(Qt.Horizontal)
        self.slider_ud.setRange(0, 180)
        self.slider_ud.setValue(0)
        self.slider_ud.valueChanged.connect(self.servo_ud)
        servo_layout.addWidget(QLabel("左右转动"))
        servo_layout.addWidget(self.slider_lr)
        servo_layout.addWidget(QLabel("上下转动"))
        servo_layout.addWidget(self.slider_ud)
        rbox.addWidget(servo_frame)

        splitter.addWidget(right)
        splitter.setSizes([680, 420])
        main_layout.addWidget(splitter)

        # 底部按钮栏
        btn_bar = QHBoxLayout()
        self.btn_start = QPushButton("⚡ 打开摄像头")
        self.btn_start.setObjectName("start")
        self.btn_start.clicked.connect(self.start_camera)
        self.btn_detect = QPushButton("📸 单次检测")
        self.btn_detect.setStyleSheet("background-color:#0ea5e9;")
        self.btn_detect.clicked.connect(self.do_single_detect)
        self.btn_close_detect = QPushButton("❌ 关闭检测")
        self.btn_close_detect.setObjectName("closeDetect")
        self.btn_close_detect.clicked.connect(self.close_detect)
        self.btn_stop = QPushButton("🛑 关闭摄像头")
        self.btn_stop.setObjectName("stop")
        self.btn_stop.clicked.connect(self.stop_camera)
        self.btn_pdf = QPushButton("📄 生成检测报告")
        self.btn_pdf.setObjectName("pdf")
        self.btn_pdf.clicked.connect(self.export_pdf)
        self.btn_complete = QPushButton("✓ 设为完成")
        self.btn_complete.setObjectName("complete")
        self.btn_complete.clicked.connect(self.mark_completed)
        self.btn_close_win = QPushButton("关闭")
        self.btn_close_win.setObjectName("close")
        self.btn_close_win.clicked.connect(self.close)

        btn_bar.addWidget(self.btn_start)
        btn_bar.addWidget(self.btn_detect)
        btn_bar.addWidget(self.btn_close_detect)
        btn_bar.addWidget(self.btn_stop)
        btn_bar.addWidget(self.btn_pdf)
        btn_bar.addWidget(self.btn_complete)
        btn_bar.addStretch()
        btn_bar.addWidget(self.btn_close_win)
        main_layout.addLayout(btn_bar)

    # 云台左右转动
    def servo_lr(self, v):
        if v > self.last_lr:
            self.car.send("L")
        elif v < self.last_lr:
            self.car.send("I")
        self.last_lr = v

    # 云台上下转动
    def servo_ud(self, v):
        if v > self.last_ud:
            self.car.send("K")
        elif v < self.last_ud:
            self.car.send("J")
        self.last_ud = v

    def update_top_label(self):
        txt = f"工单：{self.order_title}    负责人：{self.user_name}    状态：{self.current_status}"
        self.top_label.setText(txt)

    # 打开摄像头（优化：先释放旧资源）
    def start_camera(self):
        self.stop_camera()
        self.stop_all_move()
        self.ai_running = False
        self.cap = cv2.VideoCapture("http://192.168.1.1:8080/?action=stream")
        if not self.cap.isOpened():
            ret = QMessageBox.question(self, "连接失败", "小车摄像头无法连接，是否使用本地摄像头？")
            if ret:
                self.cap = cv2.VideoCapture(0)
                if not self.cap.isOpened():
                    QMessageBox.critical(self, "错误", "本地摄像头也无法打开！")
                    self.cap = None
                    return
        self.video_label.setStyleSheet("background:#000; border:1px solid #ccc;")
        self.frame_timer.start()

    # 关闭摄像头（强制释放资源）
    def stop_camera(self):
        self.frame_timer.stop()
        self.ai_running = False
        if self.cap:
            self.cap.release()
            self.cap = None
        self.video_label.setStyleSheet("background:#f9fafb; border:2px dashed #ea580c;")
        self.video_label.setText("摄像头已关闭")

    # 关闭AI检测
    def close_detect(self):
        if self.ai_running:
            self.ai_running = False
            QMessageBox.information(self, "提示", "已关闭AI实时检测")
        else:
            QMessageBox.information(self, "提示", "当前未开启检测")

    # 帧更新（增加判空防护）
    def update_frame(self):
        if not self.cap or not self.cap.isOpened():
            return
        ret, frame = self.cap.read()
        if not ret or frame is None:
            return
        self.current_frame = frame.copy()
        if self.ai_running:
            self.draw_frame, _ = detect_image(frame)
            show_frame = cv2.flip(self.draw_frame, 1)
        else:
            show_frame = cv2.flip(frame, 1)
        rgb = cv2.cvtColor(show_frame, cv2.COLOR_BGR2RGB)
        h, w, ch = rgb.shape
        qimg = QImage(rgb.data, w, h, ch * w, QImage.Format_RGB888)
        self.video_label.setPixmap(QPixmap.fromImage(qimg).scaled(
            self.video_label.size(), Qt.KeepAspectRatio))

    def do_single_detect(self):
        if self.current_frame is None:
            QMessageBox.warning(self, "提示", "请先打开摄像头！")
            return
        if not self.ai_running:
            self.ai_running = True
        now = datetime.datetime.now()
        time_str = now.strftime("%H:%M:%S")
        full_time = now.strftime("%Y-%m-%d %H:%M:%S")
        self.draw_frame, results = detect_image(self.current_frame)
        if len(results.boxes) > 0:
            conf = round(float(results.boxes.conf[0].item()), 2)
            status_text = "异常-检测到裂缝"
            type_text = "裂缝检测"
        else:
            conf = 0.0
            status_text = "正常-无裂缝"
            type_text = "常规巡检"
        os.makedirs("detect_snap", exist_ok=True)
        img_path = f"detect_snap/snap_{now.strftime('%Y%m%d%H%M%S')}.jpg"
        cv2.imwrite(img_path, self.draw_frame)
        self.detect_records.append({
            "img_path": img_path,
            "time": full_time,
            "conf": conf,
            "status": status_text
        })
        row = self.log_table.rowCount()
        self.log_table.insertRow(row)
        self.log_table.setItem(row, 0, QTableWidgetItem(time_str))
        self.log_table.setItem(row, 1, QTableWidgetItem(type_text))
        self.log_table.setItem(row, 2, QTableWidgetItem(str(conf)))
        item_status = QTableWidgetItem(status_text)
        if conf > 0:
            item_status.setForeground(QColor(220, 0, 0))
        self.log_table.setItem(row, 3, item_status)
        QMessageBox.information(self, "完成", f"本次数据已记录并截图\n当前累计 {len(self.detect_records)} 组数据")

    def export_pdf(self):
        if not self.detect_records:
            QMessageBox.warning(self, "提示", "暂无检测数据，请先执行单次检测！")
            return
        save_path, _ = QFileDialog.getSaveFileName(
            self, "保存检测报告", f"综合检测报告_{self.order_id}.pdf", "PDF (*.pdf)")
        if not save_path:
            return
        self.generated_pdf_path = save_path
        try:
            from reportlab.pdfbase import pdfmetrics
            from reportlab.pdfbase.ttfonts import TTFont
            pdfmetrics.registerFont(TTFont("SimHei", "C:/Windows/Fonts/simhei.ttf"))
            font_name = "SimHei"
        except:
            font_name = "Helvetica"
        doc = SimpleDocTemplate(save_path, pagesize=A4, leftMargin=40, rightMargin=40, topMargin=40, bottomMargin=40)
        story = []
        styles = getSampleStyleSheet()
        title_style = ParagraphStyle(
            "MainTitle", parent=styles["Heading1"],
            fontName=font_name, fontSize=20, alignment=1, spaceAfter=20
        )
        addr_style = ParagraphStyle(
            "AddrTitle", parent=styles["Heading2"],
            fontName=font_name, fontSize=16, spaceBefore=15, spaceAfter=8
        )
        text_style = ParagraphStyle(
            "NormalText", parent=styles["Normal"],
            fontName=font_name, fontSize=12, leading=18
        )
        story.append(Paragraph("裂缝智能综合检测报告", title_style))
        story.append(Spacer(1, 10))
        story.append(Paragraph(f"工单编号：{self.order_id}", text_style))
        story.append(Spacer(1, 20))
        for idx, rec in enumerate(self.detect_records, 1):
            addr_title = f"地址{idx}"
            story.append(Paragraph(addr_title, addr_style))
            story.append(Paragraph(f"检测时间：{rec['time']}", text_style))
            story.append(Paragraph(f"检测置信度：{rec['conf']}", text_style))
            if rec["conf"] > 0:
                defect = "检测发现表面裂缝缺陷，存在结构安全隐患"
                suggest = "建议及时修补，并增加巡检频次"
            else:
                defect = "未检测到裂缝，结构表面状态正常"
                suggest = "保持日常常规巡检即可"
            story.append(Paragraph(f"缺陷描述：{defect}", text_style))
            story.append(Paragraph(f"整改意见：{suggest}", text_style))
            story.append(Spacer(1, 10))
            if os.path.exists(rec["img_path"]):
                img = Image(rec["img_path"], width=500)
                img.hAlign = 1
                story.append(img)
            story.append(PageBreak())
        doc.build(story)
        QMessageBox.information(self, "成功", f"PDF报告已生成，共 {len(self.detect_records)} 组检测内容")

    def mark_completed(self):
        if self.current_status == "处理完成":
            QMessageBox.information(self, "提示", "工单已标记完成")
            return
        if self.generated_pdf_path == "—":
            QMessageBox.warning(self, "提示", "请先生成检测报告！")
            return
        self.current_status = "处理完成"
        self.update_top_label()
        self.order_status_changed.emit(
            self.order_id, "处理完成",
            datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "多点位检测完毕并出具综合报告",
            self.generated_pdf_path
        )
        QMessageBox.information(self, "完成", "工单已设为处理完成")

    # 窗口关闭：全部资源安全释放（终极防死机）
    def closeEvent(self, e):
        # 停止所有定时器
        self.move_timer.stop()
        self.frame_timer.stop()
        # 停止小车运动
        self.stop_all_move()
        # 释放摄像头
        if self.cap:
            self.cap.release()
            self.cap = None
        # 关闭TCP连接
        if self.car.sock:
            self.car.sock.close()
            self.car.sock = None
        e.accept()