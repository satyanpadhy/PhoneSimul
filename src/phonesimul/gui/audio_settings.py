"""Audio device selection. Devices are re-enumerated each time the tab is shown."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QComboBox, QFormLayout, QWidget

from phonesimul.core.media import MediaManager


class AudioSettings(QWidget):
    """Signals:
    devices_changed(int, int): (capture_idx, playback_idx) after a selection change.
    """

    devices_changed = Signal(int, int)

    def __init__(self, media_manager: MediaManager | None = None, parent=None) -> None:
        super().__init__(parent)
        self._media = media_manager or MediaManager()

        form = QFormLayout(self)
        form.setContentsMargins(16, 16, 16, 16)
        form.setSpacing(12)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.FieldsStayAtSizeHint)

        self.input_combo = QComboBox()
        self.output_combo = QComboBox()
        for label, combo in (("Input", self.input_combo), ("Output", self.output_combo)):
            combo.setAccessibleName(f"{label} device")
            combo.setMinimumWidth(320)
            combo.currentIndexChanged.connect(self._on_device_changed)
            form.addRow(label, combo)

    def showEvent(self, event) -> None:
        self.refresh_devices()
        super().showEvent(event)

    def refresh_devices(self) -> None:
        """Re-enumerate devices, keeping the current selection when it still exists."""
        selected = self.get_selected_devices()
        devices = self._media.list_audio_devices()
        for combo, wanted, keep in (
            (self.input_combo, selected[0], lambda d: d.is_input),
            (self.output_combo, selected[1], lambda d: d.is_output),
        ):
            combo.blockSignals(True)
            combo.clear()
            for dev in filter(keep, devices):
                combo.addItem(dev.name, dev.index)
            combo.setCurrentIndex(max(combo.findData(wanted), 0))
            combo.blockSignals(False)

    def _on_device_changed(self) -> None:
        capture_idx = self.input_combo.currentData()
        playback_idx = self.output_combo.currentData()
        if capture_idx is not None and playback_idx is not None:
            self.devices_changed.emit(capture_idx, playback_idx)

    def get_selected_devices(self) -> tuple[int, int]:
        """Return (capture_index, playback_index)."""
        return (
            self.input_combo.currentData() or 0,
            self.output_combo.currentData() or 0,
        )
