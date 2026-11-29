"""Measure visible transcript opens using the qualification's ChromeDriver body."""
from pathlib import Path
import urllib.error

from thread_open import BENCH, http, marker, port, service, wait


def visit(root, assets, env, url, credential):
    chrome = (assets / 'chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/'
              'Google Chrome for Testing')
    chromium_driver = assets / 'chromedriver-mac-arm64/chromedriver'
    number = port()
    driver = f'http://127.0.0.1:{number}'
    with service([chromium_driver, f'--port={number}'], root / 'webdriver.log', root, env) as process:
        wait(driver + '/status', process)
        capabilities = {'goog:chromeOptions': {'binary': str(chrome), 'args': [
            '--headless', '--window-size=1440,1000', '--no-sandbox', '--no-first-run',
            '--disable-background-networking', '--disable-sync', '--no-proxy-server',
            '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
            '--user-data-dir=' + str(root / 'chromium-testing'),
        ]}}
        session = http(driver + '/session', {'capabilities': {'alwaysMatch': capabilities}})
        endpoint = driver + '/session/' + session['value']['sessionId']
        try:
            http(endpoint + '/url', {'url': url + '/pair#token=' + credential})
            http(endpoint + '/timeouts', {'script': 25000})
            samples = []
            for visit in range(10):
                thread = visit % 2
                result = http(endpoint + '/execute/async', {
                    'script': (BENCH / 'thread_open.js').read_text(),
                    'args': [f'Synthetic thread {thread}', marker(thread, 79)],
                })['value']
                if 'ms' not in result:
                    raise RuntimeError(str(result).replace(credential, '[pairing]'))
                assert result['href'].split('?')[0].endswith(f'/fixture-{thread}')
                samples.append({'thread': thread, 'ms': result['ms']})
            return {'initial': samples[:2], 'warm': samples[2:]}
        except urllib.error.HTTPError as error:
            raise RuntimeError(error.read().decode().replace(credential, '[pairing]')) from None
        finally:
            http(endpoint, method='DELETE')
