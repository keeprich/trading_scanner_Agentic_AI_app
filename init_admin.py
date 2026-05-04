#!/usr/bin/env python3
"""Initialize an admin user and seed sample blog posts."""
import sys

sys.path.insert(0, "d:/Agentic_AI_apps/trading_scanner_app")

from app import create_app, db
from app.models import BlogPost, User


def ensure_admin_user() -> None:
    admin_user = User.query.filter_by(username="tradingmaster").first()
    if admin_user is None:
        admin_user = User(
            username="tradingmaster",
            email="admin@tradingscanner.com",
            is_admin=True,
        )
        admin_user.set_password("SecurePass123")
        db.session.add(admin_user)
        db.session.commit()
        print("Created admin user: tradingmaster")
        return
    admin_user.email = "admin@tradingscanner.com"
    admin_user.is_admin = True
    admin_user.set_password("SecurePass123")
    db.session.commit()
    print("Updated existing user: tradingmaster")


def ensure_sample_posts() -> None:
    sample_posts = [
        {
            "title": "Top 5 Trading Strategies for 2026",
            "category": "Trading",
            "author": "Sarah Mitchell",
            "excerpt": "Discover the most effective trading strategies that professional traders are using to maximize returns in today's volatile market.",
            "content": "Trading strategies have evolved significantly over the past few years. In this comprehensive guide, we explore five powerful strategies that can help you increase your profitability:\n\n1. Momentum Trading - Capitalize on price momentum\n2. Mean Reversion - Trade toward the average price\n3. Pairs Trading - Profit from relative performance\n4. Breakout Trading - Catch big moves early\n5. Risk-Reward Trading - Optimize your positions\n\nEach strategy has its own advantages and risks. The key is to find the one that matches your trading style and risk tolerance.",
            "read_time": 8,
            "featured": True,
        },
        {
            "title": "Understanding Stock Volatility",
            "category": "Analysis",
            "author": "John Anderson",
            "excerpt": "Stock volatility can be intimidating for new traders. Learn how to measure, interpret, and leverage market volatility to your advantage.",
            "content": "Volatility is one of the most important concepts in trading. It represents the amount of price movement in a stock or market index.\n\nKey metrics for measuring volatility:\n- Standard Deviation: Measures price movement around average\n- Beta: Compares stock volatility to market volatility\n- VIX Index: Measures market fear and uncertainty\n\nUnderstanding volatility helps traders:\n- Make informed trading decisions\n- Manage risk effectively\n- Identify trading opportunities\n- Set appropriate stop-losses",
            "read_time": 6,
            "featured": False,
        },
        {
            "title": "Technical Analysis Fundamentals",
            "category": "Analysis",
            "author": "Michael Chen",
            "excerpt": "Master the basics of technical analysis and learn about key indicators and chart patterns for successful trading.",
            "content": "Technical analysis is the study of historical price data to predict future price movements. Here are the fundamental concepts:\n\nChart Patterns:\n- Head and Shoulders\n- Double Top and Bottom\n- Triangles and Flags\n\nKey Indicators:\n- Moving Averages\n- RSI (Relative Strength Index)\n- MACD (Moving Average Convergence Divergence)\n- Bollinger Bands\n\nMastering these tools will significantly improve your trading decisions.",
            "read_time": 7,
            "featured": False,
        },
        {
            "title": "5 Risk Management Tips Every Trader Needs",
            "category": "Tips",
            "author": "Sarah Mitchell",
            "excerpt": "Risk management is crucial to successful trading. Discover the most important strategies to protect your capital.",
            "content": "Risk management separates successful traders from unsuccessful ones. Here are 5 essential tips:\n\n1. Position Sizing - Never risk more than 2% per trade\n2. Stop Losses - Always use stops to limit losses\n3. Diversification - Spread risk across multiple positions\n4. Risk/Reward Ratio - Target 1:2 or better\n5. Emotional Control - Stick to your plan\n\nThese practices will help protect your trading capital over the long term.",
            "read_time": 5,
            "featured": False,
        },
        {
            "title": "Tech Stocks: Opportunities and Risks",
            "category": "Market",
            "author": "John Anderson",
            "excerpt": "The tech sector remains dynamic. Explore current opportunities and potential risks in technology investing.",
            "content": "Technology stocks continue to dominate market growth but come with unique challenges:\n\nOpportunities:\n- AI and Machine Learning\n- Cloud Computing\n- Cybersecurity Solutions\n- Green Technology\n\nRisks:\n- Regulatory Pressures\n- Competition\n- Market Valuations\n- Interest Rate Sensitivity\n\nCareful analysis and diversification are essential for tech investing.",
            "read_time": 6,
            "featured": False,
        },
        {
            "title": "Portfolio Diversification Strategies",
            "category": "Tips",
            "author": "Michael Chen",
            "excerpt": "Build a well-diversified portfolio that balances growth and stability through smart allocation.",
            "content": "Diversification reduces risk by spreading investments across different asset classes:\n\nAsset Allocation:\n- 60% Stocks\n- 30% Bonds\n- 10% Cash/Alternatives\n\nSector Diversification:\n- Technology\n- Healthcare\n- Finance\n- Energy\n- Consumer\n\nGeographic Diversification:\n- Domestic Stocks\n- International Stocks\n- Emerging Markets\n\nA well-diversified portfolio can weather market volatility better than concentrated bets.",
            "read_time": 6,
            "featured": False,
        },
    ]
    existing_count = BlogPost.query.count()
    if existing_count > 0:
        print(f"Database already contains {existing_count} blog posts. Skipping sample creation.")
        return
    for post_data in sample_posts:
        db.session.add(BlogPost(**post_data))
    db.session.commit()
    print("Created 6 sample blog posts")


def main() -> None:
    app = create_app()
    with app.app_context():
        ensure_admin_user()
        ensure_sample_posts()
    print("Database initialization complete")


if __name__ == "__main__":
    main()
