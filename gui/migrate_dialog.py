"""Qt action for a one-time transfer into an independent pruned xbtd node."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile

from PyQt5.QtCore import QProcess, Qt
from PyQt5.QtWidgets import (QDialog,QFileDialog,QFormLayout,QHBoxLayout,QLabel,
    QLineEdit,QPlainTextEdit,QProgressBar,QPushButton,QSpinBox,QVBoxLayout,QWidget)
from core import DEFAULT_STATE,ROOT,Settings,load_settings,save_settings


class MigrationDialog(QDialog):
    def __init__(self,source: Settings,state_dir=DEFAULT_STATE,parent=None):
        super().__init__(parent)
        if source.backend!='existing':raise ValueError('Choose an existing Knots source first.')
        self.source=source
        self.setWindowTitle('Migrate Knots state to pruned xbtd')
        self.resize(820,650)
        self.result_settings=None
        self.completed_path=None
        self.busy=False
        self.mode=None
        self.buffer=''
        self.partial=''
        Path(state_dir).mkdir(parents=True,exist_ok=True)
        self.request_dir=tempfile.TemporaryDirectory(prefix='migration-request-',dir=state_dir)
        self.source_file=Path(self.request_dir.name)/'source.json'
        save_settings(self.source_file,source)
        self.process=QProcess(self)
        self.process.setProcessChannelMode(QProcess.MergedChannels)
        self.process.readyReadStandardOutput.connect(self.read_output)
        self.process.finished.connect(self.finished)
        self.process.errorOccurred.connect(self.failed_to_start)
        layout=QVBoxLayout(self)
        title=QLabel('CREATE AN INDEPENDENT PRUNED NODE');title.setObjectName('Title');title.setStyleSheet('font-size:21px;font-weight:bold;');layout.addWidget(title)
        note=QLabel('Transfer your local Knots node’s validated UTXO set, headers and recent undo data into a new xbtd database. Historical validation is inherited from your own Knots node; xbtd validates new blocks independently afterward. Your source node, wallets and private keys are left unchanged.');note.setWordWrap(True);layout.addWidget(note)
        self.fields=QWidget();form=QFormLayout(self.fields)
        form.addRow('Source',QLabel(f'{source.network} · localhost:{source.existing_rpc_port} · {source.existing_datadir}'))
        root=DEFAULT_STATE/'imports'/datetime.now(timezone.utc).strftime('knots-%Y%m%d-%H%M%S')
        self.destination=QLineEdit(str(root));row=QHBoxLayout();row.addWidget(self.destination)
        choose=QPushButton('Choose parent…');choose.clicked.connect(self.browse);row.addWidget(choose);form.addRow('New data root',row)
        self.p2p=QSpinBox();self.p2p.setRange(1,65535);self.p2p.setValue({'mainnet':8333,'testnet4':48333,'regtest':18444}[source.network]);form.addRow('Knots local P2P port',self.p2p)
        self.retain=QSpinBox();self.retain.setRange(288 if source.network=='mainnet' else 1,10000);self.retain.setValue(288);form.addRow('Recent rollback depth',self.retain)
        layout.addWidget(self.fields)
        self.assessment=QLabel('Check space and source validation before starting. A separate destination database is required; no second full snapshot file is kept. Source RPC responses may pause briefly during its UTXO scan.');self.assessment.setWordWrap(True);layout.addWidget(self.assessment)
        self.progress=QProgressBar();self.progress.setRange(0,100);self.progress.setValue(0);layout.addWidget(self.progress)
        self.status=QLabel('Ready for preflight.');self.status.setWordWrap(True);layout.addWidget(self.status)
        self.logs=QPlainTextEdit();self.logs.setReadOnly(True);self.logs.setMaximumBlockCount(1000);layout.addWidget(self.logs,1)
        footer=QHBoxLayout()
        self.check=QPushButton('Check source & space');self.check.clicked.connect(self.check_preflight);footer.addWidget(self.check)
        self.start=QPushButton('Create pruned xbtd profile');self.start.setObjectName('Primary');self.start.setEnabled(False);self.start.clicked.connect(self.start_migration);footer.addWidget(self.start)
        self.use=QPushButton('Use migrated profile');self.use.setObjectName('Primary');self.use.setVisible(False);self.use.clicked.connect(self.use_profile);footer.addWidget(self.use)
        self.close_button=QPushButton('Close');self.close_button.clicked.connect(self.reject);footer.addWidget(self.close_button)
        layout.addLayout(footer)
        for signal in (self.destination.textChanged,self.p2p.valueChanged,self.retain.valueChanged):signal.connect(self.invalidate_preflight)

    def browse(self):
        path=QFileDialog.getExistingDirectory(self,'Choose parent for a NEW migration data root',str(DEFAULT_STATE))
        if path:self.destination.setText(str(Path(path)/datetime.now(timezone.utc).strftime('xbtd-import-%Y%m%d-%H%M%S')))

    def invalidate_preflight(self):
        if not self.busy:self.start.setEnabled(False)

    def arguments(self,preflight):
        args=[str(ROOT/'scripts/migrate-knots.py'),'--settings',str(self.source_file),
            '--destination-root',self.destination.text().strip(),'--p2p-port',str(self.p2p.value()),'--retain',str(self.retain.value())]
        if preflight:args.append('--preflight')
        return args

    def launch(self,mode):
        if self.busy:return
        self.mode=mode;self.buffer='';self.partial='';self.busy=True
        self.fields.setEnabled(False);self.check.setEnabled(False);self.start.setEnabled(False);self.close_button.setEnabled(False)
        self.progress.setRange(0,0)
        self.status.setText('Checking source and free space…' if mode=='preflight' else 'Migration running. Keep this window open until the source export finishes.')
        self.process.setProgram(sys.executable);self.process.setArguments(self.arguments(mode=='preflight'))
        self.process.setWorkingDirectory(str(ROOT));self.process.start()

    def check_preflight(self):self.launch('preflight')
    def start_migration(self):self.launch('migration')

    def read_output(self):
        text=bytes(self.process.readAllStandardOutput()).decode(errors='replace')
        self.buffer+=text
        if self.mode=='preflight':return
        self.partial+=text
        while '\n' in self.partial:
            line,self.partial=self.partial.split('\n',1)
            self.logs.appendPlainText(line)
            try:message=json.loads(line)
            except json.JSONDecodeError:continue
            stage=message.get('stage','')
            names={'preflight':'Checking source','check-source-headers':'Checking source header compatibility before UTXO conversion','source-snapshot-scan':'Knots is scanning its validated UTXO set',
                'snapshot-transfer':'Streaming UTXOs — source is unchanged','utxos':'Converting UTXOs',
                'export-headers':'Exporting header history','headers-export':'Copying headers',
                'headers':'Validating proof-of-work headers','recent-blocks':'Copying recent blocks and undo data',
                'verify-utxo-database':'Re-reading and verifying the converted UTXO commitment',
                'validate-retained-window':'Validating recent rollback and replay','complete':'Migration complete','failed':'Migration failed'}
            self.status.setText(names.get(stage,message.get('message',stage)))
            current,total=message.get('current',0),message.get('total',0)
            if total:
                self.progress.setRange(0,1000);self.progress.setValue(min(1000,int(current*1000/total)))
            else:self.progress.setRange(0,0)
            if stage=='complete':self.completed_path=Path(message['settings'])

    def finished(self,code,status):
        self.read_output();self.busy=False
        self.fields.setEnabled(True);self.check.setEnabled(True);self.close_button.setEnabled(True)
        self.progress.setRange(0,100)
        if code:
            self.progress.setValue(0);self.status.setText('Migration did not activate a profile. Original Knots is unchanged. See details below.')
            if self.mode=='preflight':self.logs.appendPlainText(self.buffer)
            return
        if self.mode=='preflight':
            try:
                report=json.loads(self.buffer)
                needed=report['estimated_required_free_bytes']/1024**3;free=report['free_bytes']/1024**3
                self.assessment.setText(f"Validated source at height {report['source_height']:,}. Estimated space needed: {needed:.1f} GiB; available: {free:.1f} GiB. Destination: {report['destination']}")
                self.status.setText('Preflight passed. Creating the profile may take time for a large UTXO set.')
                self.start.setEnabled(True);self.progress.setValue(0)
            except (ValueError,KeyError) as error:self.logs.appendPlainText(str(error));self.status.setText('Could not read preflight result.')
        elif self.completed_path:
            self.progress.setValue(100);self.use.setVisible(True);self.start.setEnabled(False);self.check.setEnabled(False)
            self.status.setText('Independent pruned xbtd profile is ready. Original Knots remains running. Wallets/private keys were not copied. Use the profile, then start xbtd from the main window.')

    def failed_to_start(self,error):
        if error==QProcess.FailedToStart:
            self.busy=False;self.fields.setEnabled(True);self.check.setEnabled(True);self.close_button.setEnabled(True)
            self.progress.setRange(0,100);self.status.setText('Could not start migration helper: '+self.process.errorString())

    def use_profile(self):
        if self.completed_path:
            self.result_settings=load_settings(self.completed_path)
            self.accept()

    def reject(self):
        if self.busy:
            self.status.setText('Wait for migration/export to finish. The source will not be stopped or force-killed.')
            return
        super().reject()

    def closeEvent(self,event):
        if self.busy:event.ignore();self.status.setText('Wait for migration/export to finish before closing this window.')
        else:event.accept()

    def cleanup(self):
        if not self.busy:self.request_dir.cleanup()
