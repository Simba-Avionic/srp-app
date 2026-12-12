const String _defaultBaseUrl = 'http://localhost:5000';

String resolveApiBaseUrl(String envBaseUrl, {Uri? currentUri}) {
  if (envBaseUrl.isNotEmpty) {
    return envBaseUrl;
  }
  final uri = currentUri ?? Uri.base;
  if (uri.scheme == 'http' || uri.scheme == 'https') {
    return uri.origin;
  }
  return _defaultBaseUrl;
}

String get apiBaseUrl {
  const env = String.fromEnvironment('BASE_URL', defaultValue: _defaultBaseUrl);
  return resolveApiBaseUrl(env);
}

String normalizeApiUrl(String baseUrl, String path) {
  final trimmedBase = baseUrl.endsWith('/')
      ? baseUrl.substring(0, baseUrl.length - 1)
      : baseUrl;
  final normalizedPath = path.startsWith('/') ? path : '/$path';
  return '$trimmedBase$normalizedPath';
}

String apiUrl(String path) => normalizeApiUrl(apiBaseUrl, path);
