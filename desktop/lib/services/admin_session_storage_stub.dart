bool loadStoredSession() => false;

void storeSession(bool authenticated) {}

void clearAdminSession() => storeSession(false);
