from aggregator.article_signals import low_value_article_reason as reason


def test_fox_outkick_betting_promo_is_filtered():
    title = "Fanatics Sportsbook Promo Code FOXNEWS350: Bet $20, Get $350 on Iowa vs Ohio State"
    url = "https://www.foxnews.com/outkick-betting/fanatics-sportsbook-promo-code-foxnews350-bet-20-get-350"
    assert reason(title, url) is not None


def test_outkick_betting_section_filtered_even_without_promo_wording():
    url = "https://www.foxnews.com/outkick-betting/pennsylvania-sports-betting-best-sportsbooks"
    assert reason("Pennsylvania Sports Betting - Best Sportsbooks and Apps", url) is not None


def test_promo_code_title_filtered_on_any_url():
    assert reason("bet365 bonus code: Bet $10, get $200 in bonus bets for Rockets vs. Lakers",
                  "https://example.com/sports/story") == "betting"


def test_ordinary_outkick_and_sports_news_kept():
    assert reason("Tony Romo leaves CBS Sports following July DUI arrest",
                  "https://www.outkick.com/sports/tony-romo-cbs") is None
    assert reason("New York sues Kalshi for alleged illegal gambling operation",
                  "https://www.espn.com/espn/story/_/id/123/new-york-sues-kalshi") is None


def test_prediction_market_and_casino_filler_is_filtered():
    for title in ("Kalshi odds: Who will win the 2028 nomination",
                  "Kalshi traders see high odds that more than 5,100 data centers will open",
                  "Polymarket traders give Fed cut 80% chance",
                  "Trump approval odds on Kalshi hit new low",
                  "Shutdown to last 3 weeks, according to Polymarket",
                  "Prediction markets favor Mamdani",
                  "DraftKings promo: Bet $5, get $200",
                  "Best sweepstakes casinos for October",
                  "Top 10 online casinos",
                  "FanDuel sign-up offer"):
        assert reason(title, "https://example.com/story") == "betting", title


def test_reporting_about_gambling_companies_is_kept():
    for title in ("Kalshi sues Nevada regulators",
                  "CFTC approves Polymarket return to US",
                  "Kalshi raises $1 billion at $11 billion valuation",
                  "State senate passes online casino bill",
                  "Prediction markets face new scrutiny from regulators",
                  "DraftKings stock falls after earnings",
                  "Top casino executive resigns",
                  "Odds of a recession rise",
                  # Titles modelled on the ones grregis found the earlier patterns dropping (reporting,
                  # not filler): the brand followed by users, traders or predict.
                  "Hackers Swipe Millions From Polymarket Users in a Phishing Campaign",
                  "Hackers Steal About $2.7 Million From Polymarket Traders",
                  "Some Polymarket user funds stolen after account compromise",
                  "Donald Trump Jr. exits advisory role at Kalshi prediction market",
                  "Kalshi Users Under 21 Lost $8.9 Million in NYC, Probe Finds",
                  "Most Polymarket users lost money betting on the U.S. midterms",
                  "How well did Kalshi predict the midterms?",
                  "Kalshi predicts a bigger volume year, its CEO says"):
        assert reason(title, "https://example.com/story") is None, title
