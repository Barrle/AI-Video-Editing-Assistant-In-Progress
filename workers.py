
from PySide6.QtCore import QThread, Signal

from AI import LocalAI


class AIWorker(QThread):

    response_chunk = Signal(str)
    finished_response = Signal()
    error = Signal(str)

    def __init__(self, messages, timeline_snapshot=None):
        super().__init__()

        self.messages = messages
        self.timeline_snapshot = timeline_snapshot
        self.ai = LocalAI()

    def run(self):
        try:
            for chunk in self.ai.generate_response(
                self.messages,
                timeline_snapshot=self.timeline_snapshot
            ):
                if self.isInterruptionRequested():
                    break

                self.response_chunk.emit(chunk)

            self.finished_response.emit()

        except Exception as e:
            self.error.emit(str(e))
            self.finished_response.emit()
