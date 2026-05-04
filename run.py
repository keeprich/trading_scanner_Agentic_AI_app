import os

from app import create_app


if __name__ == '__main__':
    app = create_app()
    host = os.getenv("APP_HOST", "0.0.0.0")
    port = int(os.getenv("APP_PORT", "5000"))
    app_env = os.getenv("APP_ENV", "production").strip().lower()
    debug_mode = app_env == "development"

    print("\n" + "=" * 50)
    print("🚀 Trading Scanner App Starting...")
    print("=" * 50)
    print(f"🌍 Environment: {app_env}")
    print(f"📱 Open your browser and go to: http://localhost:{port}")
    print("=" * 50 + "\n")

    if debug_mode:
        app.run(host=host, port=port, debug=True, use_reloader=False)
    else:
        from waitress import serve

        serve(app, host=host, port=port, threads=8)
