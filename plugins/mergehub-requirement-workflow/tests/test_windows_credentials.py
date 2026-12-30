import ctypes
import pathlib
import sys
import unittest
import uuid
from unittest.mock import Mock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
import windows_credentials as credentials


class WindowsCredentialTests(unittest.TestCase):
    def setUp(self):
        self.target = "MergeHub-test/虚构"
        self.payload = "示例\0test-data".encode("utf-8")
        self.api = Mock()
        credentials._api.cache_clear()
        self.addCleanup(credentials._api.cache_clear)
        loader = patch.object(ctypes, "WinDLL", create=True, return_value=self.api)
        self.loader = loader.start()
        self.addCleanup(loader.stop)
        error = patch.object(ctypes, "get_last_error", create=True, return_value=1168)
        self.error = error.start()
        self.addCleanup(error.stop)

    def prepare_read(self, data, size):
        self.record = credentials._CREDENTIALW()
        self.record.CredentialBlobSize = size
        if data:
            self.buffer = ctypes.create_string_buffer(data)
            self.record.CredentialBlob = ctypes.addressof(self.buffer)

        def read(target, kind, flags, output):
            self.assertEqual((target, kind, flags), (self.target, 1, 0))
            pointer = ctypes.POINTER(credentials._CREDENTIALW)
            ctypes.cast(output, ctypes.POINTER(pointer))[0] = ctypes.pointer(self.record)
            return 1

        self.api.CredReadW.side_effect = read

    def test_write_binary_for_current_user_and_wipe_buffer(self):
        def write(pointer, flags):
            entry = ctypes.cast(pointer, ctypes.POINTER(credentials._CREDENTIALW)).contents
            self.assertEqual((entry.TargetName, entry.Type, entry.Persist), (self.target, 1, 2))
            self.assertEqual((entry.Flags, flags), (0, 0))
            self.assertEqual(entry.CredentialBlobSize, len(self.payload))
            self.assertEqual(ctypes.string_at(entry.CredentialBlob, entry.CredentialBlobSize), self.payload)
            return 1

        self.api.CredWriteW.side_effect = write
        with patch.object(ctypes, "memset", wraps=ctypes.memset) as wipe:
            credentials.save(self.target, self.payload)
            self.assertEqual(wipe.call_args.args[0].raw, bytes(len(self.payload)))
        self.loader.assert_called_once_with("advapi32.dll", use_last_error=True)
        self.api.CredWriteW.assert_called_once()

    def test_read_binary_then_release_native_allocation(self):
        self.prepare_read(self.payload, len(self.payload))
        self.assertEqual(credentials.read(self.target), self.payload)
        self.api.CredFree.assert_called_once()
        self.assertEqual(ctypes.addressof(self.api.CredFree.call_args.args[0].contents),
                         ctypes.addressof(self.record))

    def test_invalid_blob_still_released(self):
        for size in (1, 2561):
            with self.subTest(size=size):
                self.prepare_read(None, size)
                with self.assertRaises(credentials.CredentialError):
                    credentials.read(self.target)
        self.assertEqual(self.api.CredFree.call_count, 2)

    def test_missing_read_and_delete_are_idempotent(self):
        self.api.CredReadW.return_value = self.api.CredDeleteW.return_value = 0
        self.assertIsNone(credentials.read(self.target))
        self.api.CredFree.assert_not_called()
        credentials.clear(self.target)
        self.api.CredDeleteW.assert_called_once_with(self.target, 1, 0)

    def test_limit_in_bytes(self):
        credentials.save(self.target, bytes(2560))
        with self.assertRaisesRegex(credentials.CredentialError, "2560"):
            credentials.save(self.target, bytes(2561))
        self.api.CredWriteW.assert_called_once()

    def test_failures_report_only_action_and_error_code(self):
        self.error.return_value = 5
        self.api.CredReadW.return_value = self.api.CredWriteW.return_value = self.api.CredDeleteW.return_value = 0
        for operation, args in ((credentials.read, ()), (credentials.save, (self.payload,)),
                                (credentials.clear, ())):
            with self.subTest(operation=operation.__name__):
                with self.assertRaisesRegex(credentials.CredentialError, "错误码 5") as caught:
                    operation(self.target, *args)
                self.assertNotIn(self.target, str(caught.exception))
                self.assertNotIn("test-data", str(caught.exception))
        self.error.return_value = 1168
        with self.assertRaisesRegex(credentials.CredentialError, "1168"):
            credentials.save(self.target, self.payload)

    def test_library_failure_redacted(self):
        self.loader.side_effect = OSError(f"{self.target} {self.payload!r}")
        with self.assertRaises(credentials.CredentialError) as caught:
            credentials.save(self.target, self.payload)
        self.assertEqual(str(caught.exception), "无法保存 Windows 会话凭据。")

    def test_reject_truncated_target(self):
        with self.assertRaises(credentials.CredentialError):
            credentials.clear(self.target + "\0suffix")
        self.loader.assert_not_called()


@unittest.skipUnless(sys.platform == "win32", "Requires the Windows Credential Manager")
class NativeWindowsCredentialTests(unittest.TestCase):
    def test_disposable_session(self):
        target = "MergeHub-test/临时/" + uuid.uuid4().hex
        self.assertIsNone(credentials.read(target))
        try:
            payload = "示例\0fake-session".encode("utf-8")
            credentials.save(target, payload)
            self.assertEqual(credentials.read(target), payload)
            credentials.save(target, b"fake-replacement")
            self.assertEqual(credentials.read(target), b"fake-replacement")
        finally:
            credentials.clear(target)
        self.assertIsNone(credentials.read(target))
        credentials.clear(target)


if __name__ == "__main__":
    unittest.main()
