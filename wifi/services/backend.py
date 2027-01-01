from abc import ABC, abstractmethod


class WiFiBackendError(Exception):
    """Base exception for Wi-Fi backend errors."""


class WiFiBackend(ABC):
    """Interface implemented by development and live Wi-Fi backends."""

    @abstractmethod
    def create_account(self, account):
        raise NotImplementedError

    @abstractmethod
    def update_account(self, account):
        raise NotImplementedError

    @abstractmethod
    def disable_account(self, account):
        raise NotImplementedError

    @abstractmethod
    def delete_account(self, account):
        raise NotImplementedError

    @abstractmethod
    def disconnect_session(self, session):
        raise NotImplementedError

    @abstractmethod
    def get_active_sessions(self):
        raise NotImplementedError

    @abstractmethod
    def get_usage(self, session):
        raise NotImplementedError

    @abstractmethod
    def create_voucher(self, voucher):
        raise NotImplementedError

    @abstractmethod
    def update_voucher(self, voucher):
        raise NotImplementedError

    @abstractmethod
    def revoke_voucher(self, voucher):
        raise NotImplementedError
