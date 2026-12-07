import os
import subprocess
import sys
import unittest


def _startup_env():
    env = os.environ.copy()
    env.update({
        'SECRET_KEY': 'startup-test-secret-key-long-enough-12345',
        'API_TOKEN': 'startup-test-api-token-long-enough-12345',
        'DATABASE_URL': 'sqlite:///:memory:',
        'PORT': '7860',
        'PYTHONDONTWRITEBYTECODE': '1',
    })
    return env


class StartupTestCase(unittest.TestCase):
    def test_importing_app_does_not_load_numpy_or_sklearn(self):
        code = (
            'import sys; import app.run; '
            "assert 'numpy' not in sys.modules; "
            "assert not any(name == 'sklearn' or name.startswith('sklearn.') "
            'for name in sys.modules)'
        )
        subprocess.run(
            [sys.executable, '-c', code],
            check=True,
            capture_output=True,
            text=True,
            env=_startup_env(),
        )

    def test_main_prints_ready_before_starting_waitress(self):
        code = '''
import runpy
import waitress
waitress.serve = lambda app, host, port: print(f'SERVE_CALLED {port}')
runpy.run_module('app.run', run_name='__main__')
'''
        result = subprocess.run(
            [sys.executable, '-c', code],
            check=True,
            capture_output=True,
            text=True,
            env=_startup_env(),
        )
        ready = 'Server siap! Buka http://127.0.0.1:7860 (Tekan Ctrl+C untuk berhenti)'
        self.assertIn(ready, result.stdout)
        self.assertLess(result.stdout.index(ready), result.stdout.index('SERVE_CALLED 7860'))

    def test_database_url_normalization_and_sqlite_fallback(self):
        from config import BASE_DIR, Config, normalize_database_url

        self.assertEqual(
            normalize_database_url('postgres://user:pass@host:5432/dbname?sslmode=require'),
            'postgresql://user:pass@host:5432/dbname?sslmode=require',
        )
        self.assertEqual(
            normalize_database_url('postgresql://user:pass@host:5432/dbname'),
            'postgresql://user:pass@host:5432/dbname',
        )
        expected_sqlite = f"sqlite:///{BASE_DIR / 'toko_warti_jaya.db'}"
        self.assertEqual(normalize_database_url(None), expected_sqlite)
        self.assertEqual(normalize_database_url('   '), expected_sqlite)
        self.assertEqual(Config.SQLALCHEMY_ENGINE_OPTIONS, {'pool_pre_ping': True, 'pool_recycle': 300})
        self.assertFalse(Config.DEBUG)

    def test_app_starts_and_healthz_succeeds_with_ai_disabled(self):
        from app import create_app

        app = create_app({
            'TESTING': True,
            'SECRET_KEY': 'startup-test-secret-key-long-enough-12345',
            'API_TOKEN': 'startup-test-api-token-long-enough-12345',
            'SQLALCHEMY_DATABASE_URI': 'sqlite:///:memory:',
            'AI_PROVIDER': 'disabled',
        })
        client = app.test_client()
        response = client.get('/healthz')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {'status': 'ok', 'database': 'ok'})


if __name__ == '__main__':
    unittest.main()
