"""In-memory history of finished background jobs."""
from dataclasses import dataclass

from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QListWidget,
    QPlainTextEdit,
    QVBoxLayout,
)


@dataclass(frozen=True)
class JobReport:
    title: str
    cancelled: bool
    completed: tuple[str, ...]
    skipped: tuple[str, ...]
    failures: tuple[str, ...]
    completed_count: int
    skipped_count: int
    failure_count: int
    coverage: str

    @classmethod
    def from_job(cls, job):
        return cls(job.title, job.cancelled, tuple(job.completed), tuple(job.skipped),
                   tuple(job.failure_details), job.result_counts["completed"],
                   job.result_counts["skipped"], job.result_counts["failures"],
                   job.result_coverage)

    def text(self) -> str:
        state = self.state
        lines = [self.title, f"상태: {state}",
                 "취소 시 이미 처리된 항목은 되돌려지지 않습니다."]
        for label, entries, count, available in (
            ("완료", self.completed, self.completed_count, bool(self.coverage)),
            ("건너뜀", self.skipped, self.skipped_count, self.coverage == "all"),
            ("실패", self.failures, self.failure_count, True),
        ):
            if not available:
                lines.extend(("", f"{label}: 이 작업에서는 항목별 기록을 지원하지 않습니다."))
                continue
            lines.extend(("", f"{label}: {count}개", *entries))
            if count > len(entries):
                lines.append(f"... {count - len(entries)}개 항목은 표시하지 않습니다.")
        lines.extend(("", "작업 결과는 이 세션에서만 보관됩니다."))
        return "\n".join(lines)

    @property
    def state(self) -> str:
        if self.cancelled and self.failure_count:
            return "취소됨 · 오류 발생"
        if self.cancelled:
            return "취소됨"
        return "오류 발생" if self.failure_count else "완료"


class JobHistoryDialog(QDialog):
    def __init__(self, reports: list[JobReport], parent=None):
        super().__init__(parent)
        self.setWindowTitle("작업 결과")
        self.resize(850, 480)
        self.reports = list(reversed(reports))
        self.jobs = QListWidget()
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setLineWrapMode(QPlainTextEdit.NoWrap)
        for report in self.reports:
            self.jobs.addItem(f"[{report.state}] {report.title}")
        self.jobs.currentRowChanged.connect(self._show_report)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        buttons.addButton("결과 복사", QDialogButtonBox.ActionRole).clicked.connect(self.copy)
        body = QHBoxLayout()
        body.addWidget(self.jobs, 1)
        body.addWidget(self.details, 2)
        layout = QVBoxLayout(self)
        layout.addLayout(body)
        layout.addWidget(buttons)
        if self.reports:
            self.jobs.setCurrentRow(0)
        else:
            self.details.setPlainText("이 세션에서 완료된 작업이 없습니다.")

    def _show_report(self, row: int) -> None:
        self.details.setPlainText(self.reports[row].text() if 0 <= row < len(self.reports) else "")

    def copy(self) -> None:
        QApplication.clipboard().setText(self.details.toPlainText())
