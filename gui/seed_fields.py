"""Numbered entry for an English BIP39 recovery phrase."""

from bisect import bisect_left
import unicodedata

from PyQt5.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QVBoxLayout, QWidget,
)

from wallet_keys import MNEMONIC_LENGTHS, verified_mnemonic, wordlist


def resolve_word(text):
    value = unicodedata.normalize('NFKD', text).strip().lower()
    words = wordlist()
    index = bisect_left(words, value)
    if index == len(words):
        return None
    if words[index] == value:
        return value
    if len(value) == 4 and words[index].startswith(value):
        if index + 1 == len(words) or not words[index + 1].startswith(value):
            return words[index]
    return None


class SeedWord(QLineEdit):
    def keyPressEvent(self, event):
        before = len(self.text())
        super().keyPressEvent(event)
        if before != 3 or len(self.text()) != 4 or self.cursorPosition() != 4 or not event.text().isalpha():
            return
        completed = resolve_word(self.text())
        if completed and len(completed) > 4:
            self.setText(completed)
            self.setSelection(4, len(completed) - 4)

    def focusOutEvent(self, event):
        value = self.text()
        completed = resolve_word(value)
        if completed and completed != value:
            self.setText(completed)
        super().focusOutEvent(event)


class SeedFields(QWidget):
    def __init__(self):
        super().__init__()
        self.cursor_flash_time = None
        self.setStyleSheet('QLineEdit:focus { border-color: #a0a4ae; }')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        controls = QHBoxLayout()
        label = QLabel('Word count')
        controls.addWidget(label)
        self.count = QComboBox()
        for length in MNEMONIC_LENGTHS:
            self.count.addItem(str(length), length)
        label.setBuddy(self.count)
        controls.addWidget(self.count)
        self.visibility = QCheckBox('Show words')
        self.visibility.setChecked(True)
        controls.addWidget(self.visibility)
        controls.addStretch()
        layout.addLayout(controls)
        grid = QGridLayout()
        self.words = []
        self.cells = []
        for index in range(max(MNEMONIC_LENGTHS)):
            cell = QWidget()
            row = QHBoxLayout(cell)
            row.setContentsMargins(0, 0, 0, 0)
            number = QLabel(str(index + 1))
            number.setMinimumWidth(22)
            word = SeedWord()
            word.setAccessibleName(f'Seed word {index + 1}')
            word.setMaxLength(16)
            number.setBuddy(word)
            row.addWidget(number)
            row.addWidget(word)
            grid.addWidget(cell, index // 3, index % 3)
            self.words.append(word)
            self.cells.append(cell)
        layout.addLayout(grid)
        self.count.currentIndexChanged.connect(self.update_count)
        self.visibility.toggled.connect(self.show_words)
        self.update_count()

    def showEvent(self, event):
        super().showEvent(event)
        self.cursor_flash_time = QApplication.cursorFlashTime()
        QApplication.setCursorFlashTime(0)

    def hideEvent(self, event):
        if self.cursor_flash_time is not None:
            QApplication.setCursorFlashTime(self.cursor_flash_time)
            self.cursor_flash_time = None
        super().hideEvent(event)

    def update_count(self):
        length = self.count.currentData()
        for index, (cell, word) in enumerate(zip(self.cells, self.words)):
            cell.setVisible(index < length)
            if index >= length:
                word.clear()

    def show_words(self, visible):
        for word in self.words:
            word.setEchoMode(QLineEdit.Normal if visible else QLineEdit.Password)

    def phrase(self):
        words = []
        for index, field in enumerate(self.words[:self.count.currentData()], start=1):
            value = field.text().strip()
            resolved = resolve_word(value)
            if resolved is None:
                field.setFocus()
                field.selectAll()
                if len(value.split()) != 1:
                    raise ValueError(f'Enter one word in box {index}.')
                raise ValueError(f'Box {index} needs an English BIP39 word or its first four letters.')
            field.setText(resolved)
            words.append(resolved)
        try:
            return verified_mnemonic(' '.join(words))
        except ValueError as error:
            raise ValueError('All words are in the list, but the checksum is wrong. Check the spelling and order.') from error

    def clear(self):
        for word in self.words:
            word.clear()
        self.visibility.setChecked(True)
