import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/semantics.dart';
import 'package:desktop/services/admin_session.dart';
import 'package:desktop/views/admin_login_page.dart';
import 'package:desktop/views/app_shell.dart';

void main() {
  WidgetsFlutterBinding.ensureInitialized();
  if (kIsWeb) {
    SemanticsBinding.instance.ensureSemantics();
  }
  runApp(const MyApp());
}

String _initialRoute() {
  final fragment = Uri.base.fragment;
  if (fragment == '/admin' ||
      fragment == 'admin' ||
      fragment.startsWith('/admin?') ||
      fragment.startsWith('/admin/')) {
    return '/admin';
  }

  final path = Uri.base.path;
  if (path == '/admin' || path.endsWith('/admin')) {
    return '/admin';
  }

  return '/';
}

class MyApp extends StatelessWidget {
  final String? initialRouteOverride;

  const MyApp({super.key, this.initialRouteOverride});

  static Route<dynamic> generateRoute(RouteSettings settings) {
    switch (settings.name) {
      case '/admin':
        if (AdminSession.isAuthenticated) {
          return MaterialPageRoute(
            settings: settings,
            builder: (_) => const AppShell(readOnly: false),
          );
        }
        return MaterialPageRoute(
          settings: settings,
          builder: (_) => const AdminLoginPage(),
        );
      case '/':
      default:
        if (AdminSession.isAuthenticated) {
          return MaterialPageRoute(
            settings: settings,
            builder: (_) => const AppShell(readOnly: false),
          );
        }
        return MaterialPageRoute(
          settings: settings,
          builder: (_) => const AppShell(readOnly: true),
        );
    }
  }

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'SRP-APP',
      debugShowCheckedModeBanner: false,
      theme: ThemeData(
        primaryColor: const Color(0xFF1F2937),
        secondaryHeaderColor: const Color(0xFF004D40),
        colorScheme: const ColorScheme.dark(
          primary: Color(0xFF1F2937),
          secondary: Colors.blue,
          surface: Color(0xFF1F2937),
          onPrimary: Colors.white,
        ),
        appBarTheme: const AppBarTheme(
          backgroundColor: Color(0xFF1F2937),
          elevation: 0,
          iconTheme: IconThemeData(color: Colors.white),
          titleTextStyle: TextStyle(color: Colors.white),
        ),
        drawerTheme: const DrawerThemeData(
          backgroundColor: Color(0xFF1F2937),
        ),
        scaffoldBackgroundColor: Colors.white,
        textTheme: const TextTheme(
          bodyLarge: TextStyle(color: Colors.black87),
          bodyMedium: TextStyle(color: Colors.black87),
        ),
      ),
      initialRoute: initialRouteOverride ?? _initialRoute(),
      onGenerateInitialRoutes: (String initialRoute) => [
        generateRoute(RouteSettings(name: initialRoute)),
      ],
      onGenerateRoute: generateRoute,
    );
  }
}
