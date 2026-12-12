import 'package:flutter_test/flutter_test.dart';
import 'package:desktop/services/base.dart';

void main() {
  group('apiUrl path normalization', () {
    test('uses default localhost:5000 base URL in unit test environment', () {
      expect(apiBaseUrl, 'http://localhost:5000');
    });

    test('handles path with leading slash', () {
      expect(apiUrl('/save/status'), 'http://localhost:5000/save/status');
    });

    test('normalizes path without leading slash', () {
      expect(apiUrl('save/status'), 'http://localhost:5000/save/status');
    });

    test('preserves trailing slash in path', () {
      expect(apiUrl('/save/data/'), 'http://localhost:5000/save/data/');
      expect(apiUrl('save/data/'), 'http://localhost:5000/save/data/');
    });

    test('handles empty path', () {
      expect(apiUrl(''), 'http://localhost:5000/');
    });

    test('preserves query parameters', () {
      expect(
        apiUrl('/save/data?limit=100&format=json'),
        'http://localhost:5000/save/data?limit=100&format=json',
      );
      expect(
        apiUrl('save/data?limit=100'),
        'http://localhost:5000/save/data?limit=100',
      );
    });
  });

  group('normalizeApiUrl & resolveApiBaseUrl', () {
    test('trims trailing slash on base URL without creating double slashes', () {
      expect(
        normalizeApiUrl('http://localhost:5000/', '/save/status'),
        'http://localhost:5000/save/status',
      );
      expect(
        normalizeApiUrl('https://ground.local:8443/', 'engineservice/setmode'),
        'https://ground.local:8443/engineservice/setmode',
      );
    });

    test('resolveApiBaseUrl returns explicit non-empty env BASE_URL', () {
      expect(
        resolveApiBaseUrl('http://10.0.0.5:5000'),
        'http://10.0.0.5:5000',
      );
    });

    test('resolveApiBaseUrl uses http/https origin when env BASE_URL is empty',
        () {
      expect(
        resolveApiBaseUrl(
          '',
          currentUri: Uri.parse('https://srp.simle.pl:8443/admin'),
        ),
        'https://srp.simle.pl:8443',
      );
      expect(
        resolveApiBaseUrl(
          '',
          currentUri: Uri.parse('http://127.0.0.1:8080/#/admin'),
        ),
        'http://127.0.0.1:8080',
      );
    });

    test(
        'resolveApiBaseUrl safely falls back to localhost:5000 for non-http file:// URIs',
        () {
      expect(
        resolveApiBaseUrl(
          '',
          currentUri: Uri.parse('file:///home/chris/srp-app/desktop'),
        ),
        'http://localhost:5000',
      );
    });
  });
}
