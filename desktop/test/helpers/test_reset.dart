import 'package:desktop/config/admin_config.dart';
import 'package:desktop/services/admin_session.dart';
import 'package:desktop/services/method_service.dart';
import 'package:desktop/views/app_shell.dart';
import 'package:desktop/widgets/event_widget.dart';
import 'package:desktop/widgets/sidebar_widget.dart';

/// Resets every static mutable test/runtime hook across the app so no test
/// can leak state into another test.
void resetAllAppTestState({String? adminPassword}) {
  AdminSession.resetForTest();
  AdminConfig.resetForTest(password: adminPassword);
  EventWidget.serviceFactory = null;
  AppShell.defaultHttpClient = null;
  Sidebar.defaultHttpClient = null;
  MethodService.httpClient = null;
  MethodService.defaultTimeout = null;
}

/// Alias for [resetAllAppTestState].
void resetAllAppSingletons({String? adminPassword}) =>
    resetAllAppTestState(adminPassword: adminPassword);
