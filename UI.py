import difflib
import html
import json
import re
import uuid
from collections import deque
from datetime import datetime
from pathlib import Path

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QScrollArea,
    QLineEdit, QLabel, QPushButton, QDialog, QComboBox,
    QApplication, QFrame, QListWidget, QListWidgetItem,
    QMessageBox, QSizePolicy
)
from PySide6.QtCore import Qt, QTimer, QPropertyAnimation, QEasingCurve
from PySide6.QtGui import QColor, QPainter, QLinearGradient, QFont

from workers import AIWorker
from settings import DARK, LIGHT, WINDOW_SIZES, DEFAULT_WINDOW_SIZE
from davinci import ResolveBridge


class AIAssistant(QWidget):

    def __init__(self, resolve_bridge=None):
        super().__init__()
        self.resolve_bridge = resolve_bridge
        self.pending_resolve_command_id = None
        self.pending_resolve_command_started = None
        self.confirmed_edit_history = []
        self.resolve_poll_timer = QTimer(self)
        self.resolve_poll_timer.setInterval(1000)
        self.resolve_poll_timer.timeout.connect(self.update_resolve_status)

        self.setWindowTitle("AI Video Assistant")
        self.setMinimumSize(800, 600)
        self.resize(1050, 720)

        self.theme = "Dark"
        self.colors = DARK

        self.messages = []
        self.live_response = ""

        # Each conversation is stored as its own JSON file.
        self.chat_folder = Path(__file__).resolve().parent / "chats"
        self.chat_folder.mkdir(exist_ok=True)
        self.current_chat_id = uuid.uuid4().hex
        self.current_chat_created = datetime.now().isoformat(timespec="seconds")

        # Streaming state
        self.animation_queue = deque()
        self.pending_text = ""
        self.stream_finished = False
        self.worker_error = None
        self.is_generating = False
        self.live_body_label = None
        self.thinking_dots = 0
        self.thinking_timer = QTimer(self)
        self.thinking_timer.setInterval(360)
        self.thinking_timer.timeout.connect(self.update_thinking_indicator)
        self.scroll_animation = None
        # Prevent repeated scroll requests while the AI streams text.
        self.smooth_scroll_timer = QTimer(self)
        self.smooth_scroll_timer.setInterval(16)
        self.smooth_scroll_timer.timeout.connect(self.smooth_scroll_step)
        self.worker = None
        self.settings_dialog = None
        self.history_dialog = None
        self.window_size_name = DEFAULT_WINDOW_SIZE

        self.setup_ui()

        self.resolve_poll_timer.start()
        self.update_resolve_status()

        self.animation_timer = QTimer(self)
        self.animation_timer.timeout.connect(self.animate_text)

        self.apply_theme()

    # --------------------------------------------------
    # DAVINCI RESOLVE CONNECTION
    # --------------------------------------------------

    def update_resolve_status(self):
        if not hasattr(self, "resolve_status"):
            return

        # Check whether a queued Resolve command has finished.
        if (
                self.resolve_bridge is not None
                and self.pending_resolve_command_id is not None
        ):
            result = self.resolve_bridge.get_command_result(
                self.pending_resolve_command_id
            )

            if result is not None:
                completed_command_id = self.pending_resolve_command_id
                self.pending_resolve_command_id = None
                self.pending_resolve_command_started = None

                if result.get("success"):
                    self.confirmed_edit_history.append({"id": completed_command_id, "message": result.get("message", ""), "timestamp": datetime.now().isoformat(timespec="seconds")})
                    self.confirmed_edit_history = self.confirmed_edit_history[-100:]
                    self.status.setText("●  Edit completed")
                    completion_text = result.get(
                        "message", "Resolve completed the edit."
                    )
                    self.messages.append({
                        "role": "assistant",
                        "content": completion_text
                    })
                    self.save_current_chat()
                    self.render_chat(scroll_to_bottom=False)
                    QTimer.singleShot(0, self.start_smooth_scroll)
                else:
                    self.status.setText("●  Edit failed")
                    failure_text = "I couldn't complete that edit in DaVinci Resolve: " + str(
                        result.get("message", "Resolve could not complete the edit.")
                    )
                    self.messages.append({"role": "assistant", "content": failure_text})
                    self.save_current_chat()
                    self.render_chat(scroll_to_bottom=False)
                    QTimer.singleShot(0, self.start_smooth_scroll)
                    QMessageBox.warning(self, "Resolve edit failed", failure_text)

            elif (
                    self.pending_resolve_command_started is not None
                    and datetime.now().timestamp()
                    - self.pending_resolve_command_started > 30
            ):
                self.pending_resolve_command_id = None
                self.pending_resolve_command_started = None

                timeout_text = (
                    "Resolve did not confirm the edit within 30 seconds. "
                    "The edit is unconfirmed; I cannot report it as completed. "
                    "Check that the AI Video Assistant Bridge script is still running."
                )
                self.messages.append({"role": "assistant", "content": timeout_text})
                self.save_current_chat()
                self.render_chat(scroll_to_bottom=False)
                QTimer.singleShot(0, self.start_smooth_scroll)
                QMessageBox.warning(self, "No response from Resolve", timeout_text)

        if self.resolve_bridge is None:
            self.resolve_status.setStyleSheet("")
            self.resolve_status.setText("●  Resolve: Offline")
            self.resolve_status.setToolTip(
                "The local receiver could not start. Restart the AI Video Assistant "
                "after checking whether port 8765 is already in use."
            )
            return

        status = self.resolve_bridge.get_status()
        snapshot = status.get("snapshot")

        if not snapshot:
            self.resolve_status.setStyleSheet("")
            self.resolve_status.setText("●  Resolve: Waiting for timeline")
            self.resolve_status.setToolTip(
                "Open DaVinci Resolve, then choose Workspace → Scripts → Utility → "
                "AI Video Assistant Bridge."
            )
            return

        if not status.get("connected", False):
            age = status.get("age_seconds")
            age_text = (
                f"{int(age)} seconds ago"
                if age is not None else "an unknown time ago"
            )
            self.resolve_status.setStyleSheet("")
            self.resolve_status.setText("●  Resolve: Disconnected")
            self.resolve_status.setToolTip(
                f"The last timeline update arrived {age_text}.\n"
                "Check that Resolve is open and the bridge script is running."
            )
            return

        project = snapshot.get("project") or "No project"
        timeline = snapshot.get("timeline") or "No timeline"
        video_count = len(snapshot.get("video_clips", []))
        audio_count = len(snapshot.get("audio_clips", []))

        self.resolve_status.setText(f"●  {project}  /  {timeline}")
        self.resolve_status.setStyleSheet(
            "color: #35b879; font-size: 11px; font-weight: 700; padding: 8px;"
        )
        self.resolve_status.setToolTip(
            f"Project: {project}\nTimeline: {timeline}\n"
            f"Video clips: {video_count}\nAudio clips: {audio_count}\n"
            f"Bridge version: {snapshot.get('bridge_version', 'unknown')}\n"
            "Bridge active — timeline updates approximately every 2 seconds."
        )

    # --------------------------------------------------
    # BACKGROUND
    # --------------------------------------------------

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        gradient = QLinearGradient(0, 0, self.width(), self.height())

        if self.theme == "Dark":
            gradient.setColorAt(0, QColor("#191a2b"))
            gradient.setColorAt(0.5, QColor("#11121b"))
            gradient.setColorAt(1, QColor("#0c0d12"))
        else:
            gradient.setColorAt(0, QColor("#e9eaff"))
            gradient.setColorAt(0.5, QColor("#f5f6fb"))
            gradient.setColorAt(1, QColor("#ffffff"))

        painter.fillRect(self.rect(), gradient)

    # --------------------------------------------------
    # UI SETUP
    # --------------------------------------------------

    def setup_ui(self):
        main = QVBoxLayout(self)
        main.setContentsMargins(32, 26, 32, 26)
        main.setSpacing(18)

        # HEADER
        header = QHBoxLayout()
        header.setSpacing(10)

        brand = QVBoxLayout()
        brand.setSpacing(3)

        title = QLabel("AI VIDEO ASSISTANT")
        title.setObjectName("mainTitle")

        subtitle = QLabel("Your intelligent editing workspace")
        subtitle.setObjectName("subtitle")

        brand.addWidget(title)
        brand.addWidget(subtitle)

        header.addLayout(brand)
        header.addStretch()

        self.status = QLabel("●  Ready")
        self.status.setObjectName("status")
        header.addWidget(self.status)

        self.resolve_status = QLabel("●  Resolve: Waiting")
        self.resolve_status.setObjectName("resolveStatus")
        self.resolve_status.setToolTip("DaVinci Resolve timeline connection")
        header.addWidget(self.resolve_status)

        self.history_button = QPushButton("◷")
        self.history_button.setObjectName("iconButton")
        self.history_button.setToolTip("Chat history")
        self.history_button.setAccessibleName("Chat history")
        self.history_button.clicked.connect(self.show_history)
        header.addWidget(self.history_button)

        self.new_button = QPushButton("＋  New chat")
        self.new_button.setObjectName("secondaryButton")
        self.new_button.clicked.connect(self.new_session)
        header.addWidget(self.new_button)

        self.settings_button = QPushButton("⚙  Settings")
        self.settings_button.setObjectName("secondaryButton")
        self.settings_button.clicked.connect(self.show_settings)
        header.addWidget(self.settings_button)

        main.addLayout(header)

        # CHAT PANEL
        self.chat_panel = QFrame()
        self.chat_panel.setObjectName("chatPanel")

        chat_layout = QVBoxLayout(self.chat_panel)
        chat_layout.setContentsMargins(14, 14, 14, 14)

        self.chat_scroll = QScrollArea()
        self.chat_scroll.setObjectName("chatScroll")
        self.chat_scroll.setWidgetResizable(True)
        self.chat_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.chat_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )

        self.chat_content = QWidget()
        self.chat_content.setObjectName("chatContent")
        self.chat_messages_layout = QVBoxLayout(self.chat_content)
        self.chat_messages_layout.setContentsMargins(14, 14, 14, 14)
        self.chat_messages_layout.setSpacing(15)
        self.chat_messages_layout.addStretch(1)

        self.chat_scroll.setWidget(self.chat_content)
        chat_layout.addWidget(self.chat_scroll)
        main.addWidget(self.chat_panel, 1)

        # INPUT PANEL
        self.input_panel = QFrame()
        self.input_panel.setObjectName("inputPanel")

        input_main = QVBoxLayout(self.input_panel)
        input_main.setContentsMargins(16, 14, 16, 12)
        input_main.setSpacing(10)

        input_row = QHBoxLayout()
        input_row.setSpacing(12)

        self.input = QLineEdit()
        self.input.setObjectName("messageInput")
        self.input.setPlaceholderText("Message your editing assistant...")
        self.input.returnPressed.connect(self.send_message)

        self.send_button = QPushButton("Send  ➤")
        self.send_button.setObjectName("sendButton")
        self.send_button.clicked.connect(self.send_message)

        input_row.addWidget(self.input, 1)
        input_row.addWidget(self.send_button)

        input_main.addLayout(input_row)

        footer = QLabel("LOCAL AI  •  POWERED BY OLLAMA")
        footer.setObjectName("footer")
        footer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        input_main.addWidget(footer)

        main.addWidget(self.input_panel)

    # --------------------------------------------------
    # SHADOW EFFECT
    # --------------------------------------------------

    def add_shadow(self, widget, blur=28, y_offset=9, opacity=75):
        from PySide6.QtWidgets import QGraphicsDropShadowEffect

        shadow = QGraphicsDropShadowEffect(widget)
        shadow.setBlurRadius(blur)
        shadow.setOffset(0, y_offset)
        shadow.setColor(QColor(0, 0, 0, opacity))
        widget.setGraphicsEffect(shadow)

    # --------------------------------------------------
    # THEME
    # --------------------------------------------------

    def apply_theme(self):
        # Rebuilding message cards is needed to recolor their inline styles, but
        # preserve the reader's exact scroll position across that rebuild.
        old_scroll_value = self.chat_scroll.verticalScrollBar().value() if hasattr(self, "chat_scroll") else 0
        if self.scroll_animation and self.scroll_animation.state() == QPropertyAnimation.State.Running:
            self.scroll_animation.stop()
        self.colors = DARK if self.theme == "Dark" else LIGHT
        c = self.colors

        self.setStyleSheet(f"""
            QWidget {{
                font-family: 'Segoe UI';
                color: {c['text']};
            }}

            QLabel#mainTitle {{
                font-size: 22px;
                font-weight: 700;
                color: {c['text']};
                letter-spacing: 1px;
            }}

            QLabel#subtitle {{
                color: {c['muted']};
                font-size: 12px;
            }}

            QLabel#status {{
                color: {c['accent']};
                font-weight: 600;
                padding: 8px;
            }}

            QLabel#resolveStatus {{
                color: {c['muted']};
                font-size: 11px;
                font-weight: 600;
                padding: 8px;
            }}

            QFrame#chatPanel {{
                background-color: {c['surface']};
                border: 1px solid {c['border']};
                border-radius: 22px;
            }}

            QScrollArea#chatScroll,
            QWidget#chatContent {{
                background: transparent;
                border: none;
            }}

            QScrollBar:vertical {{
                background: transparent;
                width: 9px;
                margin: 4px 1px 4px 1px;
            }}

            QScrollBar::handle:vertical {{
                background: {c['border']};
                border-radius: 4px;
                min-height: 35px;
            }}

            QScrollBar::handle:vertical:hover {{
                background: {c['muted']};
            }}

            QScrollBar::add-line:vertical,
            QScrollBar::sub-line:vertical {{
                height: 0px;
            }}

            QFrame#inputPanel {{
                background-color: {c['surface']};
                border: 1px solid {c['border']};
                border-radius: 19px;
            }}

            QLineEdit#messageInput {{
                background-color: {c['surface_alt']};
                color: {c['text']};
                border: 1px solid {c['border']};
                border-radius: 13px;
                padding: 14px 16px;
                font-size: 14px;
                selection-background-color: {c['accent']};
            }}

            QLineEdit#messageInput:focus {{
                border: 1px solid {c['accent']};
            }}

            QPushButton {{
                font-size: 13px;
                font-weight: 600;
                border-radius: 12px;
                padding: 11px 17px;
            }}

            QPushButton#secondaryButton {{
                background-color: {c['surface_alt']};
                color: {c['text']};
                border: 1px solid {c['border']};
            }}

            QPushButton#secondaryButton:hover,
            QPushButton#iconButton:hover {{
                border: 1px solid {c['accent']};
                background-color: {c['surface']};
            }}

            QPushButton#iconButton {{
                min-width: 40px;
                max-width: 40px;
                min-height: 40px;
                max-height: 40px;
                padding: 0px;
                font-size: 21px;
                background-color: {c['surface_alt']};
                color: {c['text']};
                border: 1px solid {c['border']};
            }}

            QPushButton#sendButton {{
                background-color: {c['accent']};
                color: white;
                border: none;
                padding: 13px 23px;
            }}

            QPushButton#sendButton:hover {{
                background-color: #7969ee;
            }}

            QLabel#footer {{
                color: {c['muted']};
                font-size: 9px;
                letter-spacing: 1px;
            }}
        """)

        self.add_shadow(self.chat_panel, blur=32, y_offset=10, opacity=65)
        self.add_shadow(self.input_panel, blur=25, y_offset=7, opacity=55)

        self.update()
        self.render_chat(scroll_to_bottom=False)

        def restore_scroll_position():
            bar = self.chat_scroll.verticalScrollBar()
            bar.setValue(min(old_scroll_value, bar.maximum()))
        QTimer.singleShot(0, restore_scroll_position)

        if self.settings_dialog:
            self.style_settings_dialog()

        if self.history_dialog:
            self.style_history_dialog()

    # --------------------------------------------------
    # MESSAGE CARD
    # --------------------------------------------------

    def make_message_card(self, role, text):
        c = self.colors
        is_user = role == "user"

        card = QFrame()
        card.setObjectName("userMessageCard" if is_user else "assistantMessageCard")
        card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        card.setMaximumWidth(760)
        card.setMinimumWidth(180)

        if is_user:
            background = "#6557d9" if self.theme == "Dark" else "#6655df"
            border = "#8175ef"
            label_color = "#e9e6ff"
            text_color = "#ffffff"
        else:
            background = c["surface_alt"]
            border = c["border"]
            label_color = c["accent"]
            text_color = c["text"]

        card.setStyleSheet(f"""
            QFrame#{card.objectName()} {{
                background-color: {background};
                border: 1px solid {border};
                border-radius: 19px;
            }}
        """)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(19, 15, 19, 18)
        layout.setSpacing(11)

        sender = QLabel("YOU" if is_user else "AI VIDEO ASSISTANT")
        sender.setStyleSheet(f"""
            color: {label_color};
            font-size: 10px;
            font-weight: 700;
            letter-spacing: 1px;
            background: transparent;
            border: none;
        """)
        sender_row = QHBoxLayout()
        sender_row.setContentsMargins(0, 0, 0, 0)
        sender_row.addWidget(sender)
        sender_row.addStretch(1)

        copy_button = QPushButton("Copy")
        copy_button.setCursor(Qt.CursorShape.PointingHandCursor)
        copy_button.setFixedHeight(25)
        copy_button.setStyleSheet(f"""
            QPushButton {{
                color: {label_color};
                background: transparent;
                border: 1px solid {border};
                border-radius: 7px;
                padding: 2px 9px;
                font-size: 10px;
                font-weight: 600;
            }}
            QPushButton:hover {{ background: rgba(255,255,255,0.12); }}
        """)
        copy_button.setToolTip("Copy this message to the clipboard")
        copy_button.clicked.connect(
            lambda _checked=False, message_text=str(text):
                QApplication.clipboard().setText(message_text)
        )
        sender_row.addWidget(copy_button)
        layout.addLayout(sender_row)

        body = QLabel()
        body.setTextFormat(Qt.TextFormat.RichText)
        body.setWordWrap(True)
        body.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        body.setStyleSheet(f"""
            color: {text_color};
            font-size: 14px;
            background: transparent;
            border: none;
        """)
        body.setText(self.format_message(text))
        body.setMaximumWidth(710)
        layout.addWidget(body)

        self.add_shadow(
            card,
            blur=24 if is_user else 20,
            y_offset=7,
            opacity=85 if is_user else 45
        )
        return card, body

    def format_message(self, text):
        safe = html.escape(text)
        safe = safe.replace("\r\n", "\n").replace("\r", "\n")
        safe = safe.replace("\n", "<br>")
        safe = re.sub(
            r" {2,}",
            lambda match: " " + "&nbsp;" * (len(match.group()) - 1),
            safe
        )
        return (
            "<div style='line-height:165%; white-space:normal;'>"
            f"{safe}"
            "</div>"
        )

    # --------------------------------------------------
    # CHAT RENDERING
    # --------------------------------------------------

    def clear_message_widgets(self):
        while self.chat_messages_layout.count():
            item = self.chat_messages_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self.live_body_label = None
        # Keep a permanent bottom spacer so messages stay anchored at the top
        # when the conversation is short and expand naturally when it is long.
        self.chat_messages_layout.addStretch(1)

    def add_message_row(self, role, text):
        is_user = role == "user"

        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(5, 5, 5, 5)
        row_layout.setSpacing(0)

        card, body = self.make_message_card(role, text)

        if is_user:
            row_layout.addStretch(1)
            row_layout.addWidget(card, 0, Qt.AlignmentFlag.AlignRight)
        else:
            row_layout.addWidget(card, 0, Qt.AlignmentFlag.AlignLeft)
            row_layout.addStretch(1)

        self.chat_messages_layout.insertWidget(
            self.chat_messages_layout.count() - 1, row
        )
        return body

    def scroll_to_bottom(self):
        bar = self.chat_scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def start_smooth_scroll(self):
        bar = self.chat_scroll.verticalScrollBar()

        # Refresh the destination every time new content is added.
        self.smooth_scroll_target = bar.maximum()

        if not self.smooth_scroll_timer.isActive():
            self.smooth_scroll_timer.start()

    def smooth_scroll_step(self):
        bar = self.chat_scroll.verticalScrollBar()

        # The chat can grow while the AI is streaming. Always follow the
        # current bottom instead of an old maximum captured at send-time.
        self.smooth_scroll_target = bar.maximum()
        distance = self.smooth_scroll_target - bar.value()

        if distance <= 1:
            bar.setValue(self.smooth_scroll_target)
            self.smooth_scroll_timer.stop()
            return

        movement = max(1, int(distance * 0.24))
        bar.setValue(min(bar.value() + movement, self.smooth_scroll_target))

    def animate_scroll_to_bottom(self, duration=650):
        """Ease the chat viewport to the newest message instead of jumping."""
        bar = self.chat_scroll.verticalScrollBar()
        if self.scroll_animation and self.scroll_animation.state() == QPropertyAnimation.State.Running:
            self.scroll_animation.stop()
        animation = QPropertyAnimation(bar, b"value", self)
        animation.setDuration(duration)
        animation.setStartValue(bar.value())
        animation.setEndValue(bar.maximum())
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.scroll_animation = animation
        animation.start()

    def update_thinking_indicator(self):
        if not self.is_generating or self.live_response or self.live_body_label is None:
            self.thinking_timer.stop()
            return
        self.thinking_dots = (self.thinking_dots % 3) + 1
        self.live_body_label.setText(self.format_message("Thinking" + "." * self.thinking_dots))

    def render_chat(self, scroll_to_bottom=True):
        """Rebuild only for structural changes, never for every streamed token."""
        self.clear_message_widgets()

        if not self.messages and not self.is_generating:
            welcome = QWidget()
            welcome_layout = QVBoxLayout(welcome)
            welcome_layout.setContentsMargins(0, 105, 0, 70)
            welcome_layout.setSpacing(10)

            symbol = QLabel("✦")
            symbol.setAlignment(Qt.AlignmentFlag.AlignCenter)
            symbol.setStyleSheet(
                f"font-size:38px; color:{self.colors['accent']};"
            )

            heading = QLabel("What are we creating today?")
            heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
            heading.setStyleSheet(
                f"font-size:23px; font-weight:700; color:{self.colors['text']};"
            )

            hint = QLabel("Describe your next editing idea.")
            hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
            hint.setStyleSheet(
                f"font-size:13px; color:{self.colors['muted']};"
            )

            welcome_layout.addWidget(symbol)
            welcome_layout.addWidget(heading)
            welcome_layout.addWidget(hint)
            self.chat_messages_layout.insertWidget(
                self.chat_messages_layout.count() - 1, welcome
            )

        for message in self.messages:
            self.add_message_row(
                message.get("role", "assistant"),
                message.get("content", "")
            )

        if self.is_generating:
            self.live_body_label = self.add_message_row("assistant", self.live_response)

        if scroll_to_bottom:
            QTimer.singleShot(0, self.scroll_to_bottom)

    def update_live_message(self):
        if self.live_body_label is None:
            return

        # Hide the private action block while the AI is streaming.
        display_text = self.live_response
        action_start = display_text.find("[[RESOLVE")

        if action_start != -1:
            display_text = display_text[:action_start]

        self.live_body_label.setText(self.format_message(display_text))
        self.live_body_label.adjustSize()
        self.live_body_label.updateGeometry()

        card = self.live_body_label.parentWidget()
        if card is not None:
            card.updateGeometry()

        self.chat_messages_layout.activate()
        self.chat_content.updateGeometry()

        # Recalculate after Qt has processed the new label height. This keeps
        # the newest streamed text in view rather than scrolling only once.
        QTimer.singleShot(0, self.start_smooth_scroll)

    def send_message(self):
        text = self.input.text().strip()

        if not text:
            return

        if self.worker and self.worker.isRunning():
            return

        self.input.clear()
        self.messages.append({"role": "user", "content": text})
        self.save_current_chat()

        self.live_response = ""
        self.animation_queue.clear()
        self.pending_text = ""
        self.stream_finished = False
        self.worker_error = None
        self.is_generating = True

        # Render once, then smoothly bring the new prompt and thinking indicator
        # into view. The indicator is replaced by streamed text when it arrives.
        self.thinking_dots = 0
        self.render_chat(scroll_to_bottom=False)
        self.status.setText("●  Thinking...")
        self.thinking_timer.start()
        QTimer.singleShot(0, self.start_smooth_scroll)

        timeline_snapshot = None

        if self.resolve_bridge is not None:
            resolve_status = self.resolve_bridge.get_status(include_snapshot=True)

            if resolve_status.get("connected"):
                timeline_snapshot = resolve_status.get("snapshot")

        if timeline_snapshot is not None:
            # This is an audit trail of commands Resolve actually confirmed,
            # not a substitute for the live timeline snapshot.
            timeline_snapshot = dict(timeline_snapshot)
            timeline_snapshot["recent_confirmed_edits"] = self.confirmed_edit_history[-10:]

        self.worker = AIWorker(
            self.messages.copy(),
            timeline_snapshot=timeline_snapshot
        )
        self.worker.response_chunk.connect(self.receive_chunk)
        self.worker.finished_response.connect(self.finish_response)
        self.worker.error.connect(self.handle_error)
        self.worker.start()

    # --------------------------------------------------
    # STREAMED TEXT
    # --------------------------------------------------

    def receive_chunk(self, chunk):
        # Preserve Ollama's exact whitespace; never add spaces between chunks.
        if chunk:
            self.thinking_timer.stop()
        self.pending_text += chunk

        while True:
            match = re.search(r"\S+\s+", self.pending_text)
            if not match:
                break
            token = self.pending_text[:match.end()]
            self.animation_queue.append(token)
            self.pending_text = self.pending_text[match.end():]

        if self.animation_queue and not self.animation_timer.isActive():
            self.animation_timer.start(28)

    def animate_text(self):
        if self.animation_queue:
            # Batch a few words per tick to reduce relayout work on long answers.
            pieces = []
            for _ in range(min(4, len(self.animation_queue))):
                pieces.append(self.animation_queue.popleft())
            self.live_response += "".join(pieces)
            self.update_live_message()
            return

        if self.stream_finished:
            self.finalize_response()

    def finish_response(self):
        self.thinking_timer.stop()
        if self.pending_text:
            self.animation_queue.append(self.pending_text)
            self.pending_text = ""

        self.stream_finished = True

        if self.animation_queue:
            if not self.animation_timer.isActive():
                self.animation_timer.start(28)
        else:
            self.finalize_response()

    def finalize_response(self):
        self.animation_timer.stop()

        pending_action = None

        if self.worker_error:
            final_text = "Error: " + self.worker_error
            self.messages.append({
                "role": "assistant",
                "content": final_text
            })
            self.worker_error = None
            self.status.setText("●  Error")

        else:
            final_text, pending_action = self.extract_resolve_action(
                self.live_response
            )

            # Qwen 2.5 3B can occasionally ignore the structured-action
            # instruction and produce a false completion in plain text.
            # For an explicit, unambiguous time-range deletion, construct the
            # command from the user's literal timestamps instead of trusting
            # that prose. Resolve must still confirm the actual edit below.
            if self.messages and self.messages[-1].get("role") == "user":
                user_text = self.messages[-1].get("content", "")
                # Deterministic parsing for simple timestamp operations. Do not
                # trust a small local model to invent the action payload.
                ambiguous_delete_range = self.is_ambiguous_delete_range_request(user_text)
                direct_marker_remove = self.parse_remove_markers_request(user_text)
                direct_text_delete = self.parse_delete_text_request(user_text)
                direct_range = self.parse_delete_range_request(user_text)
                direct_cut = self.parse_cut_request(user_text)
                if ambiguous_delete_range:
                    pending_action = None
                    final_text = (
                        "What should I delete in that time range — video clips, audio clips, or text titles? "
                        "I haven't changed anything."
                    )
                direct_style = self.parse_style_text_request(user_text)
                # Resolve pronouns such as “delete what you just added” and
                # “change it to blue” against the latest earlier add-title request.
                previous_title = None
                previous_title_name = None
                previous_snapshot = self.resolve_bridge.get_snapshot() if self.resolve_bridge else None
                previous_duration = (previous_snapshot or {}).get("timeline_duration_seconds")
                # Prefer the most recently created title Resolve actually reports.
                if previous_snapshot:
                    recent_titles = previous_snapshot.get("text_titles", [])
                    if recent_titles:
                        def title_created_order(item):
                            name = str(item.get("name") or "")
                            match = re.search(r"- (\d{13})$", name)
                            if match:
                                return int(match.group(1))
                            start_value = item.get("start")
                            return int(start_value) if isinstance(start_value, (int, float)) else -1
                        latest = max(recent_titles, key=title_created_order)
                        previous_title = str(latest.get("text") or "").strip() or None
                        previous_title_name = str(latest.get("name") or "").strip() or None
                for previous_message in reversed(self.messages[:-1]):
                    if previous_title:
                        break
                    if previous_message.get("role") == "user":
                        previous_action = self.parse_add_text_request(
                            previous_message.get("content", ""), previous_duration
                        )
                        if previous_action:
                            previous_title = previous_action.get("text")
                            break
                if (direct_text_delete is None and previous_title and
                        re.search(r"\b(delete|remove)\b", user_text, re.I) and
                        re.search(r"\b(just added|you added|things? you added|what you added)\b", user_text, re.I)):
                    direct_text_delete = (
                        {"type": "delete_text", "clip_name": previous_title_name}
                        if previous_title_name else {"type": "delete_text", "text": previous_title}
                    )
                if (direct_style is not None and not direct_style.get("match_text") and previous_title and
                        re.search(r"\b(it|that)\b", user_text, re.I)):
                    if previous_title_name:
                        direct_style["clip_name"] = previous_title_name
                    else:
                        direct_style["match_text"] = previous_title
                marker_context = any(
                    message.get("role") == "user" and
                    re.search(r"\b(marker|markers)\b", str(message.get("content", "")), re.I)
                    for message in self.messages[:-1]
                )
                if direct_marker_remove and (not direct_marker_remove.get("needs_marker_context") or marker_context):
                    pending_action = {"type": "remove_markers", "all": True}
                    final_text = "I'm removing all timeline markers from the current Resolve timeline."
                elif ambiguous_delete_range:
                    pass
                elif direct_text_delete is not None:
                    pending_action = direct_text_delete
                    final_text = "I'm locating only the requested Text+ title objects in Resolve. Video and audio clips are excluded."
                elif direct_style is not None:
                    pending_action = direct_style
                    final_text = "I'm updating the matching existing title in Resolve, not inserting another one."
                elif direct_range is not None:
                    pending_action = direct_range
                    final_text = (
                        f"I'm sending the deletion from {direct_range['start_seconds']:.2f} "
                        f"to {direct_range['end_seconds']:.2f} seconds to Resolve."
                    )
                elif direct_cut is not None:
                    pending_action = direct_cut
                    final_text = (
                        f"I'm sending the cut at {direct_cut['seconds']:.2f} seconds "
                        f"({direct_cut['scope']} tracks) to Resolve."
                    )
                else:
                    text_snapshot = self.resolve_bridge.get_snapshot() if self.resolve_bridge else None
                    direct_text = self.parse_add_text_request(
                        user_text,
                        (text_snapshot or {}).get("timeline_duration_seconds")
                    )
                    direct_join = self.parse_join_request(user_text)
                    if direct_text is not None:
                        pending_action = direct_text
                        final_text = (
                            f"I'm sending the title '{direct_text['text']}' to Resolve "
                            f"from {direct_text['seconds']:.2f} to "
                            f"{direct_text['seconds'] + direct_text['duration_seconds']:.2f} seconds."
                        )
                    elif direct_join is not None:
                        pending_action = direct_join
                        final_text = "I'm checking the timeline for cuts that can be joined back into continuous clips."
                    undo_action = self.parse_undo_redo_request(user_text)
                    delete_intent = self.parse_delete_clip_intent(user_text)
                    if pending_action is not None:
                        pass
                    elif undo_action is not None:
                        pending_action = undo_action
                        final_text = "Sending the Undo/Redo shortcut to Resolve."
                    elif delete_intent is not None:
                        snapshot = self.resolve_bridge.get_snapshot() if self.resolve_bridge else None
                        selected = self.resolve_delete_clip_intent(delete_intent, snapshot or {}) if snapshot else None
                        if selected:
                            pending_action = {"type": "delete_clip", **selected}
                            final_text = f"I found **{selected['name']}** on {selected['track_type'].title()} Track {selected['track']}. Deleting that timeline clip without shifting later clips."
                        else:
                            pending_action = None
                            if delete_intent["kind"] == "ordinal":
                                final_text = f"I couldn't find clip number {delete_intent['number']} in the current timeline. Nothing was deleted."
                            else:
                                final_text = f"I couldn't find exactly one clip named '{delete_intent['name']}'. Nothing was deleted. If there are duplicates, tell me which track it is on."
                    elif self.is_explicit_edit_request(user_text) and pending_action is None:
                        # Do not display model-generated completion claims without a real action.
                        final_text = ("I couldn't prepare a valid editing command for Resolve, so nothing was changed. Please rephrase the edit request or give me the exact clip/position needed.")

            if pending_action and not final_text:
                action_labels = {
                    "rename_clip": "I found the requested clip and am renaming it in Resolve now.",
                    "add_marker": "I’m adding the timeline marker to Resolve now.",
                    "remove_markers": "I’m removing all timeline markers from Resolve now.",
                    "cut_timeline": "I’m positioning Resolve and cutting the requested tracks now.",
                    "delete_clip": "I found the requested clip and am deleting it now.",
                    "delete_text": "I’m deleting only matching text titles now.",
                    "add_text": "I’m adding your styled title to the timeline now.",
                    "style_text": "I’m updating the title styling now.",
                    "join_clips": "I’m checking for continuous cuts that can be joined now.",
                }
                final_text = action_labels.get(pending_action.get("type"), "I’m sending the edit to Resolve now.")

            if final_text:
                self.messages.append({
                    "role": "assistant",
                    "content": final_text
                })

            self.status.setText("●  Ready")

        self.live_response = ""
        self.pending_text = ""
        self.animation_queue.clear()
        self.stream_finished = False
        self.is_generating = False
        self.live_body_label = None

        self.save_current_chat()
        self.render_chat(scroll_to_bottom=False)
        QTimer.singleShot(0, self.start_smooth_scroll)

        if pending_action:
            QTimer.singleShot(
                0,
                lambda action=pending_action: self.offer_resolve_action(action)
            )

    @staticmethod
    def is_explicit_edit_request(user_text):
        text = str(user_text or "").strip().lower()
        return bool(re.match(
            r"^(?:please\s+)?(?:delete|remove|cut|split|add|put|make|create|insert|rename|change|set|move|trim|duplicate|copy|join|merge|combine|undo|redo|restore|mute|unmute|disable|enable)\b",
            text,
        ))

    @staticmethod
    def _parse_time_token(token):
        """Parse seconds, ordinal seconds (5th), or timeline start."""
        value = str(token or "").strip().lower()
        if value in {"start", "beginning", "zero", "0"}:
            return 0.0
        match = re.fullmatch(
            r"(\d+(?:\.\d+)?)(?:st|nd|rd|th)?\s*(?:seconds?|secs?|secounds?|sec|s)?",
            value,
        )
        if not match:
            return None
        try:
            return float(match.group(1))
        except ValueError:
            return None

    @classmethod
    def is_ambiguous_delete_range_request(cls, user_text):
        """A time range alone is not enough to decide which media type to delete."""
        text = str(user_text or "").lower().strip()
        if not re.search(r"\b(delete|remove)\b", text):
            return False
        number = r"(?:start|beginning|zero|\d+(?:\.\d+)?(?:st|nd|rd|th)?\s*(?:seconds?|secs?|secounds?|sec|s)?)"
        has_range = bool(re.search(rf"\b(?:from|between)\s+{number}\s+(?:and|to|till|until|through|-)\s+{number}\b", text))
        if not has_range:
            return False
        target_is_clear = bool(re.search(
            r"\b(text|texts|title|titles|video|visual|visuals|audio|clip|clips|everything)\b", text
        ))
        return not target_is_clear

    @classmethod
    def parse_delete_range_request(cls, user_text):
        """Parse explicit delete/remove ranges, including ranges starting at 0."""
        text = str(user_text or "").lower().strip()
        if not re.search(r"\b(delete|remove)\b", text):
            return None

        number = r"(?:start|beginning|zero|\d+(?:\.\d+)?(?:st|nd|rd|th)?\s*(?:seconds?|secs?|secounds?|sec|s)?)"
        separators = r"(?:and|to|till|until|through|-)"
        patterns = [
            rf"\bbetween\s+({number})\s+{separators}\s+({number})\b",
            rf"\bfrom\s+({number})\s+{separators}\s+({number})\b",
        ]
        match = None
        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                break
        if not match:
            return None

        start_seconds = cls._parse_time_token(match.group(1))
        end_seconds = cls._parse_time_token(match.group(2))
        if start_seconds is None or end_seconds is None or end_seconds <= start_seconds:
            return None

        scope = "audio" if re.search(r"\baudio\b", text) else (
            "video" if re.search(r"\b(video|visual|visuals)\b", text) else "all"
        )
        return {
            "type": "delete_range",
            "start_seconds": start_seconds,
            "end_seconds": end_seconds,
            "scope": scope,
        }

    @classmethod
    def parse_cut_request(cls, user_text):
        """Parse a single cut timestamp without relying on model-generated JSON."""
        text = str(user_text or "").lower().strip()
        # Do not interpret a delete-range request as a simple cut.
        if re.search(r"\b(delete|remove)\b", text):
            return None
        number = r"(?:start|beginning|zero|\d+(?:\.\d+)?(?:st|nd|rd|th)?\s*(?:seconds?|secs?|secounds?|sec|s)?)"
        patterns = [
            rf"\b(?:add|make|create|place|put)\s+(?:a\s+)?(?:cut|edit|split)\s+(?:at|on)\s+({number})\b",
            rf"\b(?:cut|split)\s+(?:the\s+)?(?:timeline\s+)?at\s+({number})\b",
        ]
        match = None
        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                break
        if not match:
            return None
        seconds = cls._parse_time_token(match.group(1))
        if seconds is None or seconds < 0:
            return None
        scope = "audio" if re.search(r"\baudio\b", text) else (
            "video" if re.search(r"\b(video|visual|visuals)\b", text) else "all"
        )
        return {"type": "cut_timeline", "seconds": seconds, "scope": scope}

    @staticmethod
    def parse_delete_clip_intent(user_text):
        """Return an ordinal/name intent for a clip deletion, never a guessed clip."""
        text = str(user_text or "").strip().lower()
        if not re.search(r"\b(delete|remove)\b", text):
            return None
        if re.search(r"\b(from|between)\b", text) and re.search(r"\b(to|till|until|through)\b", text):
            return None
        ordinal_words = {"first": 1, "1st": 1, "second": 2, "2nd": 2,
                         "third": 3, "3rd": 3, "fourth": 4, "4th": 4,
                         "fifth": 5, "5th": 5, "sixth": 6, "6th": 6,
                         "seventh": 7, "7th": 7, "eighth": 8, "8th": 8,
                         "ninth": 9, "9th": 9, "tenth": 10, "10th": 10}
        match = re.search(r"\b(?:delete|remove)\s+(?:the\s+)?(\d+(?:st|nd|rd|th)?|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)\s+(video|audio)?\s*(clips?|video|audio)\b", text)
        if match:
            token = match.group(1)
            number = ordinal_words.get(token)
            if number is None:
                try: number = int(re.match(r"\d+", token).group())
                except Exception: return None
            track_word = match.group(2) or (match.group(3) if match.group(3) in {"video", "audio"} else None)
            return {"kind": "ordinal", "number": number, "track_type": track_word}
        match = re.search(r"\b(?:delete|remove)\s+(?:the\s+)?(?:clip\s+)?(?:named|called)\s+['\"]?(.+?)['\"]?\s*$", text)
        if match:
            name = match.group(1).strip().strip("'\" .")
            return {"kind": "name", "name": name} if name else None
        match = re.search(r"\b(?:delete|remove)\s+(?:the\s+)?clip\s+['\"]?([\w .()-]+?)['\"]?\s*$", text)
        if match and match.group(1).strip().lower() not in {"between", "from", "at"}:
            name = match.group(1).strip().strip("'\" .")
            return {"kind": "name", "name": name} if name else None
        return None

    @staticmethod
    def resolve_delete_clip_intent(intent, snapshot):
        clips = []
        for track_type in ("video", "audio"):
            if intent.get("track_type") and intent["track_type"] != track_type:
                continue
            for clip in snapshot.get(track_type + "_clips", []):
                try:
                    item = {"name": str(clip.get("name", "")).strip(),
                            "track_type": track_type,
                            "track": int(clip.get("track", 0)),
                            "start_frame": int(clip.get("start", -1))}
                except (TypeError, ValueError):
                    continue
                if item["name"] and item["track"] > 0 and item["start_frame"] >= 0:
                    clips.append(item)
        clips.sort(key=lambda c: (c["start_frame"], c["track_type"], c["track"], c["name"].casefold()))
        if intent["kind"] == "ordinal":
            n = intent["number"]
            return clips[n-1] if 1 <= n <= len(clips) else None
        wanted = intent["name"].casefold()
        matches = [c for c in clips if c["name"].casefold() == wanted]
        return matches[0] if len(matches) == 1 else None

    @staticmethod
    def parse_remove_markers_request(user_text):
        """Recognize explicit requests to remove timeline markers."""
        text = str(user_text or "").strip().lower()
        if not re.search(r"\b(remove|delete|clear|erase)\b", text):
            return None
        if re.search(r"\b(marker|markers)\b", text):
            if re.search(r"\b(all|every|every single|all of them)\b", text) or re.search(r"\bmarkers?\b", text):
                return {"type": "remove_markers", "all": True}
        # “remove all of them from here” refers to markers only when the
        # immediately preceding user request in this chat was about markers.
        if re.search(r"\b(all of them|them all)\b", text):
            return {"type": "remove_markers", "all": True, "needs_marker_context": True}
        return None

    @classmethod
    def parse_join_request(cls, user_text):
        """Recognize requests to remove through-edits and restore a continuous clip."""
        text = str(user_text or "").strip().lower()
        if not re.search(r"\b(join|merge|combine)\b", text):
            return None
        if not re.search(r"\b(clips?|cuts?|edits?|splits?)\b", text):
            return None
        # This operation joins only genuine through-edits (same source and
        # continuous source frames); it cannot recreate footage that was removed.
        scope = "audio" if re.search(r"\baudio\b", text) else (
            "video" if re.search(r"\b(video|visual|visuals)\b", text) else "all"
        )
        return {"type": "join_clips", "scope": scope}

    @classmethod
    def parse_delete_text_request(cls, user_text):
        """Build a text-only deletion command; never broaden it to video/audio."""
        text = str(user_text or "").strip().lower()
        if not re.search(r"\b(delete|remove)\b", text) or not re.search(r"\b(text|title|titles)\b", text):
            return None
        range_match = re.search(
            r"\bfrom\s+(start|beginning|zero|\d+(?:\.\d+)?(?:st|nd|rd|th)?\s*(?:seconds?|secs?|sec|s)?)\s+(?:to|till|until|through|-)\s+(\d+(?:\.\d+)?(?:st|nd|rd|th)?\s*(?:seconds?|secs?|sec|s)?)\b",
            text,
        )
        if range_match:
            start = cls._parse_time_token(range_match.group(1))
            end = cls._parse_time_token(range_match.group(2))
            if start is None or end is None or end <= start:
                return None
            return {"type": "delete_text", "start_seconds": start, "end_seconds": end}
        # A request for all text in the edit is intentionally explicit.
        if re.search(r"\b(all|every|entire|whole)\b", text):
            return {"type": "delete_text", "all": True}
        match = re.search(r"\b(?:text|title)\s+(?:named|called|saying|reading)?\s*['\"]?(.+?)['\"]?$", text)
        if match:
            wanted = match.group(1).strip(" '\".,")
            if wanted and wanted not in {"object", "objects", "from", "in", "on", "off"}:
                return {"type": "delete_text", "text": wanted}
        return None

    @classmethod
    def parse_style_text_request(cls, user_text):
        """Recognize direct colour/position changes to an existing title."""
        text = str(user_text or "").strip().lower()
        if not re.search(r"\b(change|make|set|turn|update)\b", text):
            return None
        colors = {"blue":"#0000FF", "red":"#FF0000", "green":"#00FF00", "yellow":"#FFFF00",
                  "white":"#FFFFFF", "black":"#000000", "purple":"#800080", "pink":"#FFC0CB",
                  "orange":"#FFA500", "cyan":"#00FFFF"}
        color_match = re.search(r"\b(" + "|".join(colors) + r")\b", text)
        if not color_match or not re.search(r"\b(colou?r|text|title|it|that)\b", text):
            return None
        name_match = re.search(r"\b(?:text|title)\s+(?:called|named|saying)?\s*['\"]?([\w -]+?)['\"]?(?:\s+(?:to|blue|red|green|yellow|white|black|purple|pink|orange|cyan)|$)", text)
        return {"type": "style_text", "match_text": name_match.group(1).strip() if name_match else None,
                "color": colors[color_match.group(1)]}

    @classmethod
    def parse_add_text_request(cls, user_text, timeline_duration_seconds=None):
        """Build a Text+ action from ordinary wording, without relying on Qwen JSON."""
        text = str(user_text or "").strip()
        lower = text.lower()
        has_add_verb = bool(re.search(r"\b(put|add|insert|create|make)\b", lower))
        has_title_word = bool(re.search(r"\b(text|title)\b", lower))
        has_styled_title_shape = bool(re.search(
            r"\b(?:put|add|insert|create|make)\s+(?:a\s+|an\s+)?[\w' -]+\s+"
            r"from\s+\d+(?:\.\d+)?\s*(?:seconds?|secs?|sec|s)?\s+"
            r"(?:to|till|until|through)\s+\d+(?:\.\d+)?\s*(?:seconds?|secs?|sec|s)"
            r".*\b(?:colou?r|bottom|top|center|centre|middle)\b", lower
        ))
        if not has_add_verb or not (has_title_word or has_styled_title_shape):
            return None
        # “text saying Hi” / “title reading Intro”.
        content_match = re.search(
            r"\b(?:text|title)\s+(?:saying|that\s+says|reading|with\s+the\s+words)\s+(.+?)"
            r"(?=\s+(?:in|with)\s+(?:the\s+)?(?:blue|red|green|yellow|white|black|purple|pink|orange|cyan)\b"
            r"|\s+(?:at|from|between)\s+|$)", text, re.I
        )
        if not content_match:
            # Wording after timing/placement: “... from 6 to 7 sec saying Hellow”.
            content_match = re.search(
                r"\b(?:saying|that\s+says|reading|with\s+the\s+words)\s+(.+?)"
                r"(?=\s+(?:at|in)\s+(?:the\s+)?(?:top|bottom|center|centre|middle|left|right)\b|$)",
                text, re.I
            )
        if not content_match:
            # “add text Hi in blue”; avoid mistaking “text object” for the title.
            content_match = re.search(
                r"\b(?:put|add|insert|create|make)\s+(?:a\s+)?(?:text|title)\s+(?!object\b)(.+?)"
                r"(?=\s+(?:in|with)\s+(?:the\s+)?(?:blue|red|green|yellow|white|black|purple|pink|orange|cyan)\b"
                r"|\s+(?:at|from|between)\s+|$)", text, re.I
            )
        if not content_match:
            # Natural alternative: “add a Hii text from 2 to 6 seconds”.
            content_match = re.search(
                r"\b(?:put|add|insert|create|make)\s+(?:a\s+|an\s+)?(.+?)\s+(?:text|title)\b"
                r"(?=\s+(?:in|with|at|from|between)\b|$)", text, re.I
            )
        if not content_match:
            # “add a Hi from 10 to 11 sec of blue colour at the bottom”
            # explicitly describes a styled title even without the word text.
            concise_match = re.search(
                r"\b(?:put|add|insert|create|make)\s+(?:a\s+|an\s+)?(.+?)\s+"
                r"from\s+\d+(?:\.\d+)?\s*(?:seconds?|secs?|sec|s)?\s+"
                r"(?:to|till|until|through)\s+\d+(?:\.\d+)?\s*(?:seconds?|secs?|sec|s)"
                r"(?=\s+(?:of|in|with|at)\s+(?:the\s+)?(?:blue|red|green|yellow|white|black|purple|pink|orange|cyan|bottom|top|center|centre|middle)\b)",
                text, re.I
            )
            if concise_match:
                candidate = concise_match.group(1).strip().strip(" .,")
                if candidate and not re.search(r"\b(text|title|object)\b", candidate, re.I):
                    content_match = concise_match
        if not content_match:
            return None
        title_text = content_match.group(1).strip().strip(" '\".,")
        if not title_text:
            return None

        colors = {
            "blue": "#0000FF", "red": "#FF0000", "green": "#00FF00",
            "yellow": "#FFFF00", "white": "#FFFFFF", "black": "#000000",
            "purple": "#800080", "pink": "#FFC0CB", "orange": "#FFA500",
            "cyan": "#00FFFF",
        }
        color_match = re.search(r"\b(?:in|with|of)\s+(?:the\s+)?(blue|red|green|yellow|white|black|purple|pink|orange|cyan)(?:\s+colou?r)?\b", lower)
        color = colors[color_match.group(1)] if color_match else "#FFFFFF"
        centered = bool(re.search(r"\b(center|centre|middle)\b", lower))
        x = 0.5
        y = 0.5
        if re.search(r"\b(top|upper)\b", lower):
            y = 0.88
        elif re.search(r"\b(bottom|lower)\b", lower):
            y = 0.12
        if re.search(r"\bleft\b", lower):
            x = 0.15
        elif re.search(r"\bright\b", lower):
            x = 0.85

        # Resolve “to the end” against the current timeline snapshot, rather
        # than silently substituting the default five-second duration.
        end_match = re.search(
            r"\bfrom\s+(start|beginning|zero|\d+(?:\.\d+)?(?:st|nd|rd|th)?\s*(?:seconds?|secs?|sec|s)?)\s+(?:to|till|until|through)\s+(?:the\s+)?end\b",
            lower,
        )
        if end_match:
            start = cls._parse_time_token(end_match.group(1))
            try:
                total = float(timeline_duration_seconds)
            except (TypeError, ValueError):
                return None
            if start is None or total <= start:
                return None
            duration = total - start
        else:
            start = None
            duration = None

        # Parse an explicit numeric range, including ordinal/short second forms.
        time_token = r"(?:start|beginning|zero|\d+(?:\.\d+)?(?:st|nd|rd|th)?\s*(?:seconds?|secs?|sec|s)?)"
        range_match = re.search(rf"\bfrom\s+({time_token})\s+(?:to|till|until|through|-)\s+({time_token})\b", lower)
        if end_match:
            pass
        elif range_match:
            start = cls._parse_time_token(range_match.group(1))
            end = cls._parse_time_token(range_match.group(2))
            if start is None or end is None or end <= start:
                return None
            duration = end - start
        else:
            at_match = re.search(rf"\b(?:at|from)\s+(\d+(?:\.\d+)?(?:st|nd|rd|th)?\s*(?:seconds?|secs?|sec|s)?)\b", lower)
            start = cls._parse_time_token(at_match.group(1)) if at_match else 0.0
            duration = 5.0
        return {
            "type": "add_text", "text": title_text, "seconds": float(start),
            "duration_seconds": float(duration), "font": "Arial", "style": "Regular",
            "size": 0.08, "color": color, "x": x, "y": y,
        }

    @staticmethod
    def parse_undo_redo_request(user_text):
        text = str(user_text or "").strip().lower()
        if re.search(r"\b(undo|ctrl\s*\+\s*z|bring it back|reverse that|revert that)\b", text):
            return {"type": "undo"}
        if re.search(r"\b(redo|ctrl\s*\+\s*y|ctrl\s*\+\s*shift\s*\+\s*z)\b", text):
            return {"type": "redo"}
        return None

    def handle_error(self, error):
        self.worker_error = error

    def extract_resolve_action(self, response_text):
        pattern = re.compile(
            r"\[\[RESOLVE_ACTION\]\](.*?)\[\[/RESOLVE_ACTION\]\]",
            re.DOTALL
        )

        matches = list(pattern.finditer(response_text))

        if not matches:
            return response_text.strip(), None

        visible_text = pattern.sub("", response_text).strip()

        if len(matches) != 1:
            return (
                visible_text
                + "\n\nI prepared multiple editing actions, so none was sent. "
                  "Please request one action at a time.",
                None
            )

        try:
            action = json.loads(matches[0].group(1).strip())

            if not isinstance(action, dict):
                raise ValueError("The action must be a JSON object.")

            action_type = action.get("type")

            if action_type == "rename_clip":
                old_name = str(action.get("old_name", "")).strip()
                new_name = str(action.get("new_name", "")).strip()
                track_type = str(action.get("track_type", "")).strip().lower()
                target = str(action.get("target", "timeline")).strip().lower()
                track = action.get("track")
                start_frame = action.get("start_frame")

                if not old_name or len(old_name) > 255:
                    raise ValueError("The current clip name is invalid.")
                if not new_name or len(new_name) > 255:
                    raise ValueError("The new clip name must be 1–255 characters.")
                if track_type not in {"video", "audio"}:
                    raise ValueError("The clip track type is invalid.")
                if target not in {"timeline", "media_pool"}:
                    raise ValueError("The rename target is invalid.")
                if isinstance(track, bool) or not isinstance(track, int) or track < 1:
                    raise ValueError("The clip track number is invalid.")
                if isinstance(start_frame, bool) or start_frame is None:
                    raise ValueError(
                        "Resolve did not provide a valid timeline position for the matched clip."
                    )
                try:
                    start_frame = int(start_frame)
                except (TypeError, ValueError):
                    raise ValueError("The clip position is invalid.")
                if start_frame < 0:
                    raise ValueError("The clip position is invalid.")

                return visible_text, {
                    "type": "rename_clip",
                    "target": target,
                    "old_name": old_name,
                    "new_name": new_name,
                    "track_type": track_type,
                    "track": track,
                    "start_frame": start_frame,
                }

            if action_type == "join_clips":
                scope = str(action.get("scope", "all")).lower()
                if scope not in {"all", "video", "audio"}:
                    raise ValueError("The join track scope is invalid.")
                return visible_text, {"type": "join_clips", "scope": scope}

            if action_type == "remove_markers":
                if not action.get("all"):
                    raise ValueError("Only an explicit remove-all-markers command is supported.")
                return visible_text, {"type": "remove_markers", "all": True}

            if action_type == "delete_text":
                clean = {"type": "delete_text"}
                if action.get("all"):
                    clean["all"] = True
                elif action.get("clip_name"):
                    clean["clip_name"] = str(action["clip_name"]).strip()
                elif action.get("text"):
                    clean["text"] = str(action["text"]).strip()
                elif action.get("start_seconds") is not None and action.get("end_seconds") is not None:
                    clean["start_seconds"] = float(action["start_seconds"])
                    clean["end_seconds"] = float(action["end_seconds"])
                    if clean["start_seconds"] < 0 or clean["end_seconds"] <= clean["start_seconds"]:
                        raise ValueError("The title time range is invalid.")
                else:
                    raise ValueError("Specify all titles, a title's text, or a time range.")
                return visible_text, clean

            if action_type == "delete_range":
                start_seconds = float(action.get("start_seconds", -1))
                end_seconds = float(action.get("end_seconds", -1))
                scope = str(action.get("scope", "all")).lower()
                if start_seconds < 0 or end_seconds <= start_seconds or scope not in {"all", "video", "audio"}:
                    raise ValueError("The deletion range or track scope is invalid.")
                return visible_text, {"type": "delete_range", "start_seconds": start_seconds, "end_seconds": end_seconds, "scope": scope}

            if action_type in {"cut_timeline", "delete_clip", "add_text", "style_text"}:
                if action_type == "cut_timeline":
                    seconds = float(action.get("seconds", -1))
                    scope = str(action.get("scope", "all")).lower()
                    if seconds < 0 or seconds != seconds or seconds == float("inf"):
                        raise ValueError("The cut timestamp is invalid.")
                    if scope not in {"all", "video", "audio", "clip"}:
                        raise ValueError("The cut scope is invalid.")
                    clean = {"type": action_type, "seconds": seconds, "scope": scope}
                    if scope == "clip":
                        clean.update({"clip_name": str(action.get("clip_name", "")).strip(), "track_type": str(action.get("track_type", "")).lower(), "track": int(action.get("track", 0)), "start_frame": int(action.get("start_frame", -1))})
                elif action_type == "delete_clip":
                    clean = {"type": action_type, "clip_name": str(action.get("clip_name", "")).strip(), "track_type": str(action.get("track_type", "video")).lower(), "track": int(action.get("track", 0)), "start_frame": int(action.get("start_frame", -1))}
                    if not clean["clip_name"] or clean["track_type"] not in {"video", "audio"} or clean["track"] < 1 or clean["start_frame"] < 0:
                        raise ValueError("The exact clip name and timeline location are required for deletion.")
                else:
                    clean = dict(action)
                    clean["type"] = action_type
                    if action_type == "add_text":
                        clean["text"] = str(action.get("text", "")).strip()
                        clean["seconds"] = float(action.get("seconds", 0))
                        clean["duration_seconds"] = float(action.get("duration_seconds", 5.0))
                        if (not clean["text"] or clean["seconds"] < 0
                                or clean["duration_seconds"] <= 0
                                or clean["seconds"] != clean["seconds"]
                                or clean["duration_seconds"] != clean["duration_seconds"]
                                or clean["seconds"] == float("inf")
                                or clean["duration_seconds"] == float("inf")):
                            raise ValueError("The title text, position, or duration is invalid.")
                    elif action_type == "style_text":
                        clean["match_text"] = str(action.get("match_text") or "").strip()
                        if not clean.get("color") and not clean.get("font") and not clean.get("style") and clean.get("x") is None and clean.get("y") is None:
                            raise ValueError("No title styling change was specified.")
                return visible_text, clean

            if action_type != "add_marker":
                raise ValueError("Unsupported editing action.")

            seconds = action.get("seconds")

            if isinstance(seconds, bool):
                raise ValueError("The marker position is invalid.")

            seconds = float(seconds)

            if (
                    seconds < 0
                    or seconds != seconds
                    or seconds == float("inf")
                    or seconds == float("-inf")
            ):
                raise ValueError("The marker position is invalid.")

            name = str(
                action.get("name", "AI Assistant Marker")
            ).strip()

            if not name or len(name) > 100:
                raise ValueError("The marker name must be 1–100 characters.")

            color = str(action.get("color", "Blue")).strip().title()

            if color not in {"Blue", "Cyan", "Green", "Yellow", "Red"}:
                raise ValueError("The requested marker color is unsupported.")

            note = str(action.get("note", "")).strip()

            if len(note) > 1000:
                raise ValueError("The marker note is too long.")

            clean_action = {
                "type": "add_marker",
                "seconds": seconds,
                "name": name,
                "color": color,
                "note": note
            }

            return visible_text, clean_action

        except (ValueError, TypeError, KeyError) as error:
            action_names = {
                "rename_clip": "clip rename",
                "add_marker": "timeline marker",
                "cut_timeline": "timeline cut",
                "delete_clip": "clip deletion",
                "add_text": "text title",
                "style_text": "text styling",
                "join_clips": "clip joining",
            }
            action_label = action_names.get(
                action.get("type") if isinstance(locals().get("action"), dict) else None,
                "editing action",
            )
            return (
                visible_text
                + f"\n\nI couldn't validate the proposed {action_label}: "
                + str(error),
                None
            )

    def offer_resolve_action(self, action):
        if self.resolve_bridge is None:
            QMessageBox.warning(
                self,
                "Resolve is offline",
                "I prepared the edit, but the Resolve connection is offline."
            )
            return

        if self.pending_resolve_command_id is not None:
            QMessageBox.warning(
                self,
                "Another edit is pending",
                "Please wait for the previous Resolve edit to finish."
            )
            return

        status = self.resolve_bridge.get_status(include_snapshot=False)

        if not status.get("connected"):
            QMessageBox.warning(
                self,
                "Resolve is disconnected",
                "I prepared the edit, but Resolve is not currently connected."
            )
            return

        snapshot = self.resolve_bridge.get_snapshot()

        if not snapshot or not snapshot.get("timeline"):
            QMessageBox.warning(
                self,
                "No active timeline",
                "Open a timeline in DaVinci Resolve before editing."
            )
            return

        if action.get("type") in {"join_clips", "add_text", "style_text", "delete_text", "remove_markers"} and snapshot.get("bridge_version") != "2.2.0":
            current_version = snapshot.get("bridge_version") or "older/unknown"
            QMessageBox.warning(
                self,
                "Resolve Bridge needs updating",
                f"Resolve is still running Bridge {current_version}. Close Resolve completely, "
                "restart the assistant so it installs Bridge 2.2.0, then run the Utility bridge script again. "
                "No edit was sent."
            )
            return

        if action.get("type") == "add_marker":
            duration = snapshot.get("timeline_duration_seconds")
            if duration is not None and action.get("seconds", 0) > float(duration):
                QMessageBox.warning(
                    self,
                    "Marker is outside the timeline",
                    "That marker position is beyond the current timeline duration."
                )
                return

        if action.get("type") == "rename_clip":
            requested_name = action.get("old_name", "")
            candidates = []
            for track_type in ("video", "audio"):
                for clip in snapshot.get(track_type + "_clips", []):
                    clip_name = str(clip.get("name", "")).strip()
                    try:
                        track_number = int(clip.get("track", -1))
                        start_frame = int(clip.get("start", -1))
                    except (TypeError, ValueError):
                        continue
                    if clip_name and track_number >= 1 and start_frame >= 0:
                        candidates.append({
                            "name": clip_name,
                            "track_type": track_type,
                            "track": track_number,
                            "start_frame": start_frame,
                        })

            # Prefer the exact timeline location proposed by the AI.
            exact_location = [
                clip for clip in candidates
                if clip["name"].casefold() == requested_name.casefold()
                and clip["track_type"] == action.get("track_type")
                and clip["track"] == action.get("track")
                and clip["start_frame"] == action.get("start_frame")
            ]

            selected = exact_location[0] if len(exact_location) == 1 else None

            # If the AI/user spelling is slightly off, find a single strong
            # name match in the actual timeline. Never guess between duplicates.
            if selected is None:
                exact_name_matches = [
                    clip for clip in candidates
                    if clip["name"].casefold() == requested_name.casefold()
                ]
                if len(exact_name_matches) == 1:
                    selected = exact_name_matches[0]
                elif len(exact_name_matches) > 1:
                    selected = None
                else:
                    scored = []
                    wanted = requested_name.casefold().strip()
                    for clip in candidates:
                        score = difflib.SequenceMatcher(
                            None, wanted, clip["name"].casefold()
                        ).ratio()
                        scored.append((score, clip))
                    scored.sort(key=lambda item: item[0], reverse=True)
                    if scored and scored[0][0] >= 0.62:
                        best_score = scored[0][0]
                        close = [
                            clip for score, clip in scored
                            if best_score - score < 0.06
                        ]
                        if len(close) == 1:
                            selected = close[0]

            if selected is None:
                QMessageBox.warning(
                    self,
                    "Which clip do you mean?",
                    "I couldn't confidently match that name to one clip. "
                    "Please use a more exact clip name, or include its video/audio "
                    "track number. Nothing was renamed."
                )
                return

            action["old_name"] = selected["name"]
            action["track_type"] = selected["track_type"]
            action["track"] = selected["track"]
            action["start_frame"] = selected["start_frame"]

            # The user explicitly requested this rename. Show the exact match
            # in chat/status, then execute without asking for permission.
            target_description = (
                "Media Pool source (this can rename every timeline use of this file)"
                if action.get("target") == "media_pool"
                else f'{selected["track_type"].title()} Track {selected["track"]} timeline clip'
            )
            self.messages.append({
                "role": "assistant",
                "content": (
                    f'I matched **{selected["name"]}** on {target_description}. '
                    f'Renaming it to **{action["new_name"]}** now.'
                )
            })
            self.save_current_chat()
            self.render_chat(scroll_to_bottom=False)
            QTimer.singleShot(0, self.start_smooth_scroll)
            self.status.setText(
                f'●  Renaming "{selected["name"]}" to "{action["new_name"]}"'
            )

        # Commands explicitly requested by the user execute directly.
        action_type = action.get("type")
        if action_type not in {"add_marker", "remove_markers", "rename_clip", "cut_timeline", "delete_clip", "delete_range", "delete_text", "add_text", "style_text", "undo", "redo", "join_clips"}:
            self.status.setText("●  Unsupported Resolve command")
            return

        command_id = uuid.uuid4().hex
        command = dict(action)
        command["id"] = command_id

        try:
            self.resolve_bridge.queue_command(command)
        except Exception as error:
            QMessageBox.warning(
                self,
                "Could not send edit",
                str(error)
            )
            return

        self.pending_resolve_command_id = command_id
        self.pending_resolve_command_started = datetime.now().timestamp()
        self.status.setText("●  Sending edit to Resolve...")

    # --------------------------------------------------
    # LOCAL CHAT STORAGE
    # --------------------------------------------------

    def chat_file(self, chat_id):
        # Only allow a simple generated ID in the chats directory.
        if not re.fullmatch(r"[a-f0-9]{32}", chat_id):
            raise ValueError("Invalid chat ID.")
        return self.chat_folder / f"chat_{chat_id}.json"

    def chat_title(self, messages):
        for message in messages:
            if message.get("role") == "user":
                title = message.get("content", "").strip().replace("\n", " ")
                if title:
                    return title[:48] + ("…" if len(title) > 48 else "")
        return "New conversation"

    def save_current_chat(self):
        if not self.messages:
            return

        now = datetime.now().isoformat(timespec="seconds")
        data = {
            "id": self.current_chat_id,
            "title": self.chat_title(self.messages),
            "created_at": self.current_chat_created,
            "updated_at": now,
            "messages": self.messages
        }

        try:
            self.chat_folder.mkdir(exist_ok=True)
            file_path = self.chat_file(self.current_chat_id)
            temporary_path = file_path.with_suffix(".tmp")
            temporary_path.write_text(
                json.dumps(data, ensure_ascii=False, indent=2),
                encoding="utf-8"
            )
            temporary_path.replace(file_path)
        except (OSError, ValueError) as error:
            self.status.setText("●  Save error")
            print(f"Could not save chat: {error}")

    def read_saved_chats(self):
        chats = []

        if not self.chat_folder.exists():
            return chats

        for file_path in self.chat_folder.glob("chat_*.json"):
            try:
                data = json.loads(file_path.read_text(encoding="utf-8"))
                chat_id = data.get("id", "")
                if not re.fullmatch(r"[a-f0-9]{32}", chat_id):
                    continue
                if not isinstance(data.get("messages"), list):
                    continue
                chats.append(data)
            except (OSError, json.JSONDecodeError):
                continue

        chats.sort(
            key=lambda item: item.get("updated_at", ""),
            reverse=True
        )
        return chats

    # --------------------------------------------------
    # CHAT HISTORY WINDOW
    # --------------------------------------------------

    def show_history(self):
        if self.worker and self.worker.isRunning():
            self.status.setText("●  Wait for the response to finish")
            return

        if self.history_dialog:
            self.history_dialog.raise_()
            self.history_dialog.activateWindow()
            self.refresh_history_list()
            return

        dialog = QDialog(self)
        dialog.setObjectName("historyDialog")
        dialog.setWindowTitle("Chat history")
        dialog.setMinimumSize(500, 520)
        dialog.resize(540, 590)
        self.history_dialog = dialog

        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(24, 23, 24, 22)
        layout.setSpacing(13)

        heading = QLabel("Chat history")
        heading.setObjectName("historyHeading")

        description = QLabel("Open a previous conversation or remove one you no longer need.")
        description.setObjectName("historyDescription")

        self.history_list = QListWidget()
        self.history_list.setObjectName("historyList")
        self.history_list.itemDoubleClicked.connect(
            lambda _item: self.open_selected_chat()
        )

        buttons = QHBoxLayout()
        buttons.setSpacing(10)

        self.delete_chat_button = QPushButton("Delete")
        self.delete_chat_button.setObjectName("deleteButton")
        self.delete_chat_button.clicked.connect(self.delete_selected_chat)

        buttons.addWidget(self.delete_chat_button)
        buttons.addStretch()

        self.open_chat_button = QPushButton("Open chat")
        self.open_chat_button.setObjectName("historyOpenButton")
        self.open_chat_button.clicked.connect(self.open_selected_chat)

        self.close_history_button = QPushButton("Close")
        self.close_history_button.setObjectName("historyCloseButton")
        self.close_history_button.clicked.connect(dialog.close)

        buttons.addWidget(self.close_history_button)
        buttons.addWidget(self.open_chat_button)

        layout.addWidget(heading)
        layout.addWidget(description)
        layout.addWidget(self.history_list, 1)
        layout.addLayout(buttons)

        self.refresh_history_list()
        self.style_history_dialog()

        dialog.finished.connect(self.history_closed)

        screen = QApplication.screenAt(self.frameGeometry().center())
        if screen is None:
            screen = QApplication.primaryScreen()

        if screen:
            center = screen.availableGeometry().center()
            dialog.move(
                center.x() - dialog.width() // 2,
                center.y() - dialog.height() // 2
            )

        dialog.show()

    def refresh_history_list(self):
        if not hasattr(self, "history_list"):
            return

        self.history_list.clear()
        chats = self.read_saved_chats()

        if not chats:
            item = QListWidgetItem("No saved conversations yet")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.history_list.addItem(item)
            return

        for chat in chats:
            title = chat.get("title") or "Untitled conversation"
            updated = chat.get("updated_at", "")
            try:
                readable_date = datetime.fromisoformat(updated).strftime(
                    "%d %b %Y  •  %I:%M %p"
                )
            except (ValueError, TypeError):
                readable_date = "Saved conversation"

            item = QListWidgetItem(f"{title}\n{readable_date}")
            item.setData(Qt.ItemDataRole.UserRole, chat["id"])
            self.history_list.addItem(item)

    def selected_history_id(self):
        item = self.history_list.currentItem()
        if item is None:
            return None
        return item.data(Qt.ItemDataRole.UserRole)

    def open_selected_chat(self):
        if self.worker and self.worker.isRunning():
            return

        chat_id = self.selected_history_id()
        if not chat_id:
            return

        try:
            file_path = self.chat_file(chat_id)
            data = json.loads(file_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError) as error:
            QMessageBox.warning(
                self, "Could not open chat",
                f"This conversation could not be opened.\n\n{error}"
            )
            return

        self.current_chat_id = chat_id
        self.current_chat_created = data.get(
            "created_at", datetime.now().isoformat(timespec="seconds")
        )
        self.messages = data.get("messages", [])
        self.live_response = ""
        self.animation_queue.clear()
        self.pending_text = ""
        self.stream_finished = False
        self.worker_error = None
        self.is_generating = False
        self.live_body_label = None
        self.thinking_timer.stop()

        self.render_chat(scroll_to_bottom=True)
        self.status.setText("●  Conversation opened")

        if self.history_dialog:
            self.history_dialog.close()

    def delete_selected_chat(self):
        chat_id = self.selected_history_id()
        if not chat_id:
            return

        answer = QMessageBox.question(
            self,
            "Delete conversation?",
            "This will permanently delete this conversation and its local file. "
            "This action cannot be undone.",
            QMessageBox.StandardButton.Yes |
            QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )

        if answer != QMessageBox.StandardButton.Yes:
            return

        try:
            file_path = self.chat_file(chat_id)
            if file_path.exists():
                file_path.unlink()
        except (OSError, ValueError) as error:
            QMessageBox.warning(
                self, "Delete failed",
                f"The conversation could not be deleted.\n\n{error}"
            )
            return

        if chat_id == self.current_chat_id:
            self.messages = []
            self.live_response = ""
            self.is_generating = False
            self.live_body_label = None
            self.current_chat_id = uuid.uuid4().hex
            self.current_chat_created = datetime.now().isoformat(timespec="seconds")
            self.render_chat()
            self.status.setText("●  Chat deleted")

        self.refresh_history_list()

    def style_history_dialog(self):
        if not self.history_dialog:
            return

        c = self.colors
        self.history_dialog.setStyleSheet(f"""
            QDialog#historyDialog {{
                background-color: {c['surface']};
                color: {c['text']};
                border: 1px solid {c['border']};
            }}

            QLabel {{
                background: transparent;
                color: {c['text']};
                font-family: 'Segoe UI';
            }}

            QLabel#historyHeading {{
                font-size: 23px;
                font-weight: 700;
            }}

            QLabel#historyDescription {{
                color: {c['muted']};
                font-size: 12px;
            }}

            QListWidget#historyList {{
                background-color: {c['surface_alt']};
                color: {c['text']};
                border: 1px solid {c['border']};
                border-radius: 13px;
                padding: 7px;
                outline: none;
                font-size: 13px;
            }}

            QListWidget#historyList::item {{
                padding: 13px 12px;
                margin: 3px;
                border-radius: 9px;
            }}

            QListWidget#historyList::item:selected {{
                background-color: {c['accent']};
                color: white;
            }}

            QPushButton {{
                border-radius: 10px;
                padding: 11px 16px;
                font-weight: 600;
            }}

            QPushButton#deleteButton {{
                background-color: {c['surface_alt']};
                color: #e06b75;
                border: 1px solid {c['border']};
            }}

            QPushButton#historyOpenButton {{
                background-color: {c['accent']};
                color: white;
                border: none;
            }}

            QPushButton#historyCloseButton {{
                background-color: {c['surface_alt']};
                color: {c['text']};
                border: 1px solid {c['border']};
            }}
        """)

    def history_closed(self):
        self.history_dialog = None
        self.history_list = None

    # --------------------------------------------------
    # NEW CHAT
    # --------------------------------------------------

    def new_session(self):
        if self.worker and self.worker.isRunning():
            self.status.setText("●  Wait for the response to finish")
            return

        self.save_current_chat()

        self.animation_timer.stop()
        self.thinking_timer.stop()
        self.messages = []
        self.live_response = ""
        self.pending_text = ""
        self.animation_queue.clear()
        self.stream_finished = False
        self.worker_error = None
        self.is_generating = False
        self.live_body_label = None

        self.current_chat_id = uuid.uuid4().hex
        self.current_chat_created = datetime.now().isoformat(timespec="seconds")

        self.render_chat()
        self.status.setText("●  New chat")

    # --------------------------------------------------
    # SETTINGS
    # --------------------------------------------------

    def show_settings(self):
        if self.settings_dialog:
            self.settings_dialog.raise_()
            self.settings_dialog.activateWindow()
            return

        dialog = QDialog(self)
        dialog.setObjectName("settingsDialog")
        dialog.setWindowTitle("Settings")
        dialog.setFixedSize(430, 390)

        self.settings_dialog = dialog

        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(28, 26, 28, 24)
        layout.setSpacing(17)

        heading = QLabel("Settings")
        heading.setObjectName("settingsHeading")

        description = QLabel("Customize your editing workspace.")
        description.setObjectName("settingsDescription")

        layout.addWidget(heading)
        layout.addWidget(description)

        section = QLabel("APPEARANCE")
        section.setObjectName("sectionLabel")
        layout.addWidget(section)

        layout.addWidget(QLabel("Color theme"))

        self.theme_combo = QComboBox()
        self.theme_combo.addItems(["Dark", "Light"])
        self.theme_combo.setCurrentText(self.theme)
        self.theme_combo.currentTextChanged.connect(self.change_theme)
        layout.addWidget(self.theme_combo)

        layout.addWidget(QLabel("Window size"))

        self.size_combo = QComboBox()
        self.size_combo.addItems(list(WINDOW_SIZES.keys()))
        self.size_combo.setCurrentText(self.window_size_name)
        self.size_combo.currentTextChanged.connect(self.change_window_size)
        layout.addWidget(self.size_combo)

        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setObjectName("settingsDivider")
        layout.addWidget(divider)

        close_button = QPushButton("Done")
        close_button.setObjectName("settingsDone")
        close_button.clicked.connect(dialog.close)
        layout.addWidget(close_button)

        self.style_settings_dialog()

        screen = QApplication.screenAt(self.frameGeometry().center())
        if screen is None:
            screen = QApplication.primaryScreen()

        if screen:
            center = screen.availableGeometry().center()
            dialog.move(
                center.x() - dialog.width() // 2,
                center.y() - dialog.height() // 2
            )

        dialog.finished.connect(self.settings_closed)
        dialog.show()

    def style_settings_dialog(self):
        if not self.settings_dialog:
            return

        c = self.colors
        self.settings_dialog.setStyleSheet(f"""
            QDialog#settingsDialog {{
                background-color: {c['surface']};
                color: {c['text']};
                border: 1px solid {c['border']};
            }}

            QLabel {{
                background: transparent;
                color: {c['text']};
                font-family: 'Segoe UI';
            }}

            QLabel#settingsHeading {{
                font-size: 23px;
                font-weight: 700;
            }}

            QLabel#settingsDescription {{
                font-size: 12px;
                color: {c['muted']};
            }}

            QLabel#sectionLabel {{
                font-size: 10px;
                font-weight: 700;
                color: {c['accent']};
            }}

            QComboBox {{
                background-color: {c['surface_alt']};
                color: {c['text']};
                border: 1px solid {c['border']};
                border-radius: 10px;
                padding: 11px 13px;
                font-size: 13px;
                min-height: 20px;
            }}

            QComboBox QAbstractItemView {{
                background-color: {c['surface']};
                color: {c['text']};
                selection-background-color: {c['accent']};
                selection-color: white;
                outline: none;
            }}

            QFrame#settingsDivider {{
                background-color: {c['border']};
                max-height: 1px;
                border: none;
            }}

            QPushButton#settingsDone {{
                background-color: {c['accent']};
                color: white;
                border: none;
                border-radius: 10px;
                padding: 12px;
                font-weight: 700;
            }}
        """)

    def settings_closed(self):
        self.settings_dialog = None

    def change_theme(self, theme):
        self.theme = theme
        self.apply_theme()

    def change_window_size(self, size):
        self.window_size_name = size
        width, height = WINDOW_SIZES[size]
        self.resize(width, height)

