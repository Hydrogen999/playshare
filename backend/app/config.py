from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    APP_NAME: str = "Zuno"
    SECRET_KEY: str = "dev-secret-change-me-in-production-please"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24 * 365  # renewed each time the app is opened
    DATABASE_URL: str = "sqlite:///./playsphere.db"
    CORS_ORIGINS: str = "http://localhost:8000,http://127.0.0.1:8000"
    REDIS_URL: str = "redis://localhost:6379/0"

    ADMIN_USERNAMES: str = ""
    # The Flutter app has its own admin screen for verification requests that signs in with a normal
    # account. True keeps it working (limited to verification only). Set False once you only use /admin.
    ADMIN_APP_TOKEN_ACCESS: bool = True
    ENABLE_DOCS: bool = False            # the /docs API explorer: off on real servers unless you set ENABLE_DOCS=true

    # Paystack (Nigeria — NGN)
    PAYSTACK_SECRET_KEY: str = ""
    PAYSTACK_PUBLIC_KEY: str = ""
    PAYSTACK_BASE_URL: str = "https://api.paystack.co"
    PAYSTACK_CALLBACK_URL: str = "http://localhost:8000/buy/callback"

    # Flutterwave (Global — USD/EUR/GBP)
    FLW_SECRET_KEY: str = ""

    # Live video (LiveKit Cloud or your own LiveKit server). Leave empty until you have an account.
    LIVEKIT_URL: str = ""
    LIVEKIT_API_KEY: str = ""
    LIVEKIT_API_SECRET: str = ""
    FLW_PUBLIC_KEY: str = ""
    FLW_SECRET_HASH: str = ""
    FLW_BASE_URL: str = "https://api.flutterwave.com/v3"
    FLW_CALLBACK_URL: str = "http://localhost:8000/buy/flw-callback"

    # USDT (crypto) through NOWPayments. Leave empty to hide the crypto option.
    NOWPAYMENTS_API_KEY: str = ""
    NOWPAYMENTS_IPN_SECRET: str = ""
    NOWPAYMENTS_BASE_URL: str = "https://api.nowpayments.io/v1"
    NOWPAYMENTS_PAY_CURRENCY: str = "usdttrc20"
    # Public https address of this server (e.g. https://playshare.onrender.com), used for payment callbacks.
    PUBLIC_BASE_URL: str = ""

    # Account verification (paid badge)
    VERIFICATION_RETURN_URL: str = ""   # page shown after Flutterwave checkout; default = <site>/verification/done

    # Calls: optional TURN relay so calls connect on mobile data / strict NATs.
    # Option A (coturn "static-auth-secret"): TURN_URLS + TURN_SECRET
    # Option B (fixed login, e.g. Metered/Twilio): TURN_URLS + TURN_USERNAME + TURN_CREDENTIAL
    TURN_URLS: str = ""                 # comma separated, e.g. turn:turn.example.com:3478,turns:turn.example.com:5349
    TURN_SECRET: str = ""
    TURN_USERNAME: str = ""
    TURN_CREDENTIAL: str = ""

    # Email codes (signup + password reset) sent through Resend's HTTPS API
    # (Render's free plan blocks SMTP). Leave empty to disable email codes.
    RESEND_API_KEY: str = ""
    MAIL_FROM: str = ""                 # e.g. "Zuno <no-reply@yourdomain.com>"

    # Push notifications (Firebase Cloud Messaging, HTTP v1). Paste the whole
    # service-account JSON (Firebase console > Project settings > Service accounts)
    # into this one environment variable. Empty = pushes are skipped.
    FCM_SERVICE_ACCOUNT_JSON: str = ""

    # AI reply hints in chat (Premium only). Get a Gemini key at aistudio.google.com and
    # put it in the environment. Empty = the free built-in helper is used.
    AI_MODE: str = "auto"                   # auto | local (free built-in helper only) | llm (paid AI only)

    # ---- settings the code reads but config.py did not define (a missing one crashed the route) ----

    # Cloudinary media storage. Empty = files stay in the database.
    CLOUDINARY_CLOUD_NAME: str = ""
    CLOUDINARY_API_KEY: str = ""
    CLOUDINARY_API_SECRET: str = ""

    # Older name for the Firebase key that services/push.py still reads.
    FIREBASE_SERVICE_ACCOUNT_JSON: str = ""

    # Console (services/console_auth.py)
    CONSOLE_SECRET: str = ""
    CONSOLE_ALLOWED_IPS: str = ""       # comma separated; empty = any IP
    CONSOLE_TOKEN_MINUTES: int = 60
    GEMINI_API_KEY: str = ""
    GOOGLE_API_KEY: str = ""            # also accepted, in case the key was saved under this name
    GEMINI_MODEL: str = "gemini-3.5-flash-lite"   # small and fast

    @property
    def turn_list(self) -> list[str]:
        return [u.strip() for u in self.TURN_URLS.split(",") if u.strip()]

    @property
    def cors_list(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @property
    def admin_usernames(self) -> list[str]:
        return [u.strip() for u in self.ADMIN_USERNAMES.split(",") if u.strip()]


settings = Settings()
# Calls/messages and announcements once used two names for the same Firebase key: either one works.
settings.FCM_SERVICE_ACCOUNT_JSON = settings.FCM_SERVICE_ACCOUNT_JSON or settings.FIREBASE_SERVICE_ACCOUNT_JSON
settings.FIREBASE_SERVICE_ACCOUNT_JSON = settings.FCM_SERVICE_ACCOUNT_JSON
