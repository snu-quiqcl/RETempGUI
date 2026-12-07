"""Frequency-band editor local to the fluorescence experiment."""
from PyQt5 import QtCore, QtWidgets


class BandEditor(QtWidgets.QGroupBox):
    changed = QtCore.pyqtSignal()

    def __init__(self, parent=None):
        super().__init__('Frequency bands (Hz)', parent)
        layout = QtWidgets.QVBoxLayout(self)
        self.table = QtWidgets.QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(['On', 'Name', 'From', 'To', ''])
        self.table.verticalHeader().hide()
        self.table.setMinimumHeight(160)
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(4, QtWidgets.QHeaderView.ResizeToContents)
        layout.addWidget(self.table)
        self.add_button = QtWidgets.QPushButton('+ Add band')
        self.add_button.clicked.connect(lambda: self.add_band())
        layout.addWidget(self.add_button)

    def add_band(self, band=None):
        if band is None:
            used = {b['name'] for b in self.value()}
            index = 1
            while f'B{index}' in used:index += 1
            band = dict(name=f'B{index}', low_hz=50., high_hz=70., enabled=True)
        row = self.table.rowCount();self.table.insertRow(row)
        enabled = QtWidgets.QCheckBox();enabled.setChecked(band['enabled'])
        name = QtWidgets.QLineEdit(band['name'])
        self.table.setCellWidget(row, 0, enabled);self.table.setCellWidget(row, 1, name)
        enabled.toggled.connect(self.changed);name.textChanged.connect(self.changed)
        for column, key in ((2, 'low_hz'), (3, 'high_hz')):
            spin = QtWidgets.QDoubleSpinBox();spin.setRange(0, 50_000_000);spin.setDecimals(3)
            spin.setValue(band[key]);spin.setMinimumWidth(75);spin.valueChanged.connect(self.changed)
            self.table.setCellWidget(row, column, spin)
        remove = QtWidgets.QPushButton('×');remove.setToolTip('Remove frequency band')
        self.table.setCellWidget(row, 4, remove)
        remove.clicked.connect(lambda: self.remove_band(remove))
        self.changed.emit()

    def remove_band(self, button):
        for row in range(self.table.rowCount()):
            if self.table.cellWidget(row, 4) is button:
                self.table.removeRow(row);self.changed.emit();return

    def value(self):
        return [dict(name=self.table.cellWidget(row, 1).text().strip(),
                     low_hz=self.table.cellWidget(row, 2).value(),
                     high_hz=self.table.cellWidget(row, 3).value(),
                     enabled=self.table.cellWidget(row, 0).isChecked())
                for row in range(self.table.rowCount())]

    def populate(self, bands):
        with QtCore.QSignalBlocker(self):
            self.table.setRowCount(0)
            for band in bands:self.add_band(band)
        self.changed.emit()
