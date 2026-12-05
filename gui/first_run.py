"""Storage setup for a new managed xbtd profile."""
from dataclasses import replace

from PyQt5.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QPushButton, QSpinBox, QVBoxLayout,
)

from core import NETWORKS, Settings, save_settings, validate_storage_mode


class FirstRunSetup(QDialog):
    def __init__(self, settings_file, parent=None):
        super().__init__(parent)
        self.settings_file = settings_file
        self.result_settings = None
        self.setWindowTitle('Set up xbtd Desktop')
        self.setMinimumWidth(465)
        layout = QVBoxLayout(self)
        intro = QLabel('Choose how this computer will store the XBT mainnet blockchain.')
        intro.setWordWrap(True)
        layout.addWidget(intro)

        form = QFormLayout()
        self.storage = QComboBox()
        self.storage.addItem('Pruned · keep recent blocks', 'pruned')
        self.storage.addItem('Full archival · keep all blocks', 'full')
        form.addRow('Storage mode', self.storage)
        self.prune_target = QSpinBox()
        self.prune_target.setRange(1536, 10000000)
        self.prune_target.setValue(2048)
        self.prune_target.setSingleStep(256)
        self.prune_target.setSuffix(' MiB')
        form.addRow('Block storage target', self.prune_target)
        folder = QHBoxLayout()
        self.data_root = QLineEdit(str((settings_file.parent / 'profiles').resolve()))
        folder.addWidget(self.data_root)
        browse = QPushButton('Choose…')
        browse.clicked.connect(self.choose_folder)
        folder.addWidget(browse)
        form.addRow('Data folder', folder)
        layout.addLayout(form)

        self.notes = QLabel()
        self.notes.setWordWrap(True)
        layout.addWidget(self.notes)
        buttons = QDialogButtonBox()
        buttons.addButton('Save setup', QDialogButtonBox.AcceptRole)
        buttons.addButton('Advanced settings', QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.storage.currentIndexChanged.connect(self.storage_changed)
        self.storage_changed()

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, 'Choose data folder', self.data_root.text())
        if folder:
            self.data_root.setText(folder)

    def storage_changed(self):
        pruned = self.storage.currentData() == 'pruned'
        self.prune_target.setEnabled(pruned)
        self.notes.setText(
            'A pruned node validates the full chain and discards older block files. '
            'The target covers retained block files. The index and chainstate need additional disk space.'
            if pruned else
            'An archival node keeps the entire block history. '
            'Choose a drive with enough space for the full chain and future growth.'
        )

    def accept(self):
        p2p_port, rpc_port = NETWORKS['mainnet']
        settings = replace(
            Settings(), network='mainnet', p2p_port=p2p_port, rpc_port=rpc_port,
            data_root=self.data_root.text().strip(), descriptor_wallets=True,
            prune_mib=self.prune_target.value() if self.storage.currentData() == 'pruned' else 0,
        )
        try:
            validate_storage_mode(settings)
            save_settings(self.settings_file, settings)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, 'Setup could not be saved', str(error))
            return
        self.result_settings = settings
        super().accept()
