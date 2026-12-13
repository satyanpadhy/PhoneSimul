"""Account dialog - create/edit a SIP account.

Only the SIP URI is required: registrar and username default to its domain and user parts.
Passwords go to the OS keyring when one is available, so they never land in the YAML file.
"""

from __future__ import annotations

from pydantic import ValidationError
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
)

from phonesimul.core.config import AccountConfig, format_validation_error


def keyring_available() -> bool:
    try:
        import keyring  # noqa: F401
    except ImportError:
        return False
    return True


class AccountDialog(QDialog):
    def __init__(self, parent=None, account: AccountConfig | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Edit Account" if account else "Add Account")
        self.setMinimumWidth(440)
        self._original = account

        form = QFormLayout(self)
        form.setSpacing(10)

        self.account_id = QLineEdit(placeholderText="defaults to the user part")
        self.display_name = QLineEdit()
        self.sip_uri = QLineEdit(placeholderText="sip:1001@pbx.example.com")
        self.registrar = QLineEdit()
        self.proxy = QLineEdit(placeholderText="optional outbound proxy / SBC")
        self.transport = QComboBox()
        self.transport.addItems(["udp", "tcp", "tls"])
        self.auth_username = QLineEdit()
        self.auth_password = QLineEdit(echoMode=QLineEdit.EchoMode.Password)
        self.store = QComboBox()
        self.store.addItem("OS keyring", "keyring")
        self.store.addItem("Config file (plaintext)", "file")
        if not keyring_available():
            self.store.model().item(0).setEnabled(False)
            self.store.setCurrentIndex(1)
            self.store.setToolTip("pip install 'phonesimul[keyring]' to store passwords securely")
        self.reg_expiry = QSpinBox(minimum=10, maximum=86400, value=300, suffix=" s")
        self.register_on_start = QCheckBox("Register", checked=True)
        self.error = QLabel(styleSheet="color: #eb5757;", wordWrap=True)
        self.error.hide()

        for widget, name in (
            (self.sip_uri, "SIP URI"), (self.auth_password, "Password"), (self.store, "Store password in"),
            (self.display_name, "Name"), (self.account_id, "Id"), (self.auth_username, "Username"),
            (self.registrar, "Registrar"), (self.proxy, "Proxy"), (self.transport, "Transport"),
            (self.reg_expiry, "Expiry"),
        ):  # fmt: skip
            widget.setAccessibleName(name)
            form.addRow(name, widget)
        form.addRow("", self.register_on_start)
        form.addRow(self.error)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

        ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.sip_uri.textChanged.connect(lambda: ok.setEnabled(bool(self._uri_parts()[1])))
        self.sip_uri.textChanged.connect(self._update_defaults)

        if account:
            self._load_account(account)
        self.sip_uri.textChanged.emit(self.sip_uri.text())
        self.sip_uri.setFocus()
        self._result: AccountConfig | None = None

    def _uri_parts(self) -> tuple[str, str]:
        """(user, domain) of the entered SIP URI."""
        uri = self.sip_uri.text().strip().removeprefix("sips:").removeprefix("sip:")
        user, _, domain = uri.rpartition("@")
        return user, domain.split(";")[0]

    def _update_defaults(self) -> None:
        user, domain = self._uri_parts()
        self.auth_username.setPlaceholderText(user)
        self.account_id.setPlaceholderText(user or "defaults to the user part")
        self.registrar.setPlaceholderText(f"sip:{domain}" if domain else "")

    def _load_account(self, acc: AccountConfig) -> None:
        self.account_id.setText(acc.id)
        self.display_name.setText(acc.display_name)
        self.sip_uri.setText(acc.sip_uri)
        self.registrar.setText(acc.registrar)
        self.proxy.setText(acc.proxy[0] if acc.proxy else "")
        self.auth_username.setText(acc.auth_username)
        self.auth_password.setText(acc.auth_password)
        if acc.password_keyring:
            self.auth_password.setPlaceholderText("stored in keyring (type to replace)")
        self.store.setCurrentIndex(0 if acc.password_keyring and keyring_available() else 1)
        self.register_on_start.setChecked(acc.register_on_start)
        self.reg_expiry.setValue(acc.reg_expiry)
        self.transport.setCurrentText(acc.transport)

    def _accept(self) -> None:
        try:
            self._result = self._build()
        except ValidationError as exc:
            self.error.setText(format_validation_error(exc))
            self.error.show()
            return
        self.accept()

    def _build(self) -> AccountConfig:
        user, domain = self._uri_parts()
        use_keyring = self.store.currentData() == "keyring"
        password = self.auth_password.text()
        keep_old_keyring = use_keyring and not password and self._original and self._original.password_keyring
        base = self._original.model_dump() if self._original else {}
        for key in ("display_name", "sip_uri", "registrar", "proxy", "auth_username", "auth_password",
                    "transport", "register_on_start", "reg_expiry", "id", "password_keyring",
                    "password_env", "password_file"):  # fmt: skip
            base.pop(key, None)
        return AccountConfig(
            **base,
            id=self.account_id.text().strip(),
            display_name=self.display_name.text().strip(),
            sip_uri=self.sip_uri.text().strip(),
            registrar=self.registrar.text().strip() or (f"sip:{domain}" if domain else ""),
            proxy=[p] if (p := self.proxy.text().strip()) else [],
            auth_username=self.auth_username.text().strip() or user,
            auth_password="" if use_keyring else password,
            password_keyring=use_keyring and bool(password or keep_old_keyring),
            transport=self.transport.currentText(),  # type: ignore[arg-type]
            register_on_start=self.register_on_start.isChecked(),
            reg_expiry=self.reg_expiry.value(),
        )

    @property
    def new_password(self) -> str:
        """Password typed in the dialog (to save in the keyring)."""
        return self.auth_password.text()

    def get_account_config(self) -> AccountConfig:
        return self._result if self._result is not None else self._build()
