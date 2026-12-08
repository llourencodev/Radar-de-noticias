import ssl
import unittest

from app import http


class ExtraIntermediatesTest(unittest.TestCase):
    def test_pems_are_valid_and_loaded(self):
        pems = sorted(http._CERTS_DIR.glob("*.pem"))
        self.assertTrue(pems, "app/certs deveria ter ao menos um .pem")
        for pem in pems:
            ctx = ssl.create_default_context()
            ctx.load_verify_locations(cafile=str(pem))  # falha se o arquivo estiver corrompido
        self.assertIsNotNone(http.ssl_context())


if __name__ == "__main__":
    unittest.main()
