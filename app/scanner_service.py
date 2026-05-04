import json
import os
import pickle
import random
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from threading import Lock
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

try:
    import numpy as np
    import pandas as pd
except ImportError:
    np = None
    pd = None

try:
    from huggingface_hub import HfApi, hf_hub_download
except ImportError:
    HfApi = None
    hf_hub_download = None

load_model = None


def _resolve_load_model() -> Any:
    """Lazily import Keras model loader to avoid heavy startup import cost."""
    global load_model
    if callable(load_model):
        return load_model
    try:
        from keras.models import load_model as keras_load_model
    except Exception:
        return None
    load_model = keras_load_model
    return load_model


@dataclass
class SymbolState:
    symbol: str
    price: float
    history: deque


class RealTimeScannerService:
    """Scanner service using OANDA candles with an automatic simulation fallback."""

    def __init__(self) -> None:
        self._lock = Lock()
        instruments_env = os.getenv("OANDA_INSTRUMENTS", "")
        configured = [symbol.strip().upper() for symbol in instruments_env.split(",") if symbol.strip()]
        self._instruments = configured or ["EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD"]

        self._oanda_token = os.getenv("OANDA_API_TOKEN", "").strip()
        self._oanda_account_id = os.getenv("OANDA_ACCOUNT_ID", "").strip()
        self._oanda_env = os.getenv("OANDA_ENV", "practice").strip().lower()
        self._granularity = os.getenv("OANDA_GRANULARITY", "M5").strip().upper() or "M5"
        self._candle_count = int(os.getenv("OANDA_CANDLE_COUNT", "500"))
        self._base_units = int(os.getenv("OANDA_BASE_UNITS", "5000"))
        self._hf_token = (
            os.getenv("HF_TOKEN", "").strip()
            or os.getenv("HUGGINGFACEHUB_API_TOKEN", "").strip()
            or os.getenv("HUGGINGFACE_TOKEN", "").strip()
        )
        self._hf_repo_id = os.getenv("HF_REPO_ID", "keeprich/forex-transformer-trading-pre-prod").strip()
        self._serper_api_key = os.getenv("SERPER_API_KEY", "").strip()
        self._analysis_cache_seconds = int(os.getenv("FUNDAMENTAL_CACHE_SECONDS", "3600"))
        self._signal_validity_seconds = int(
            os.getenv("SIGNAL_VALIDITY_SECONDS", str(self._analysis_cache_seconds))
        )
        self._decision_mode = os.getenv("DECISION_MODE", "model_run").strip().lower() or "model_run"
        self._serper_recency = os.getenv("SERPER_RECENCY", "qdr:d").strip() or "qdr:d"
        self._sequence_length = 60
        self._min_trade_pips = float(os.getenv("MIN_TRADE_PIPS", "15"))
        self._fallback_trade_pips = float(os.getenv("FALLBACK_TRADE_PIPS", "20"))
        self._fallback_sl_ratio = float(os.getenv("FALLBACK_SL_RATIO", "0.5"))
        self._min_model_confidence_to_trade = float(os.getenv("MIN_MODEL_CONFIDENCE_TO_TRADE", "0.55"))
        allow_fallback = os.getenv("ALLOW_FALLBACK_TRADES", "false").strip().lower()
        self._allow_fallback_trades = allow_fallback in ("1", "true", "yes", "on")
        self._feature_columns = [
            "adj_close",
            "RSI",
            "SMA_50",
            "EMA_50",
            "BB_Mid",
            "BB_Upper",
            "BB_Lower",
        ]

        self._model_cache: dict[str, tuple[Any, Any]] = {}
        self._model_failures: set[str] = set()
        self._hf_api = HfApi(token=self._hf_token) if HfApi else None

        self._symbols: dict[str, SymbolState] = {}
        self._analysis_cache: dict[str, tuple[datetime, dict]] = {}

    def _compute_rsi(self, prices: list[float], period: int = 14) -> float:
        if len(prices) < period + 1:
            return 50.0

        gains = 0.0
        losses = 0.0
        for idx in range(-period, 0):
            delta = prices[idx] - prices[idx - 1]
            if delta >= 0:
                gains += delta
            else:
                losses += abs(delta)

        avg_gain = gains / period
        avg_loss = losses / period
        if avg_loss == 0:
            return 100.0

        rs = avg_gain / avg_loss
        return 100 - (100 / (1 + rs))

    def _mean(self, values: list[float]) -> float:
        return sum(values) / len(values) if values else 0.0

    def _classify_signal(self, prices: list[float]) -> str:
        rsi = self._compute_rsi(prices)
        sma_20 = self._mean(prices[-20:]) if len(prices) >= 20 else self._mean(prices)
        ema_fast = self._mean(prices[-8:])
        last_price = prices[-1]

        # Borrowed from the knowledgebase strategy family: trend + momentum checks.
        if last_price > sma_20 and ema_fast > sma_20 and rsi < 70:
            return "BUY"
        if last_price < sma_20 and ema_fast < sma_20 and rsi > 30:
            return "SELL"
        return "HOLD"

    def _next_tick(self, current: float) -> float:
        # Simulate mild intraday drift and volatility.
        drift = random.uniform(-0.0035, 0.0035)
        return max(0.00001, current * (1 + drift))

    def _base_url(self, oanda_env: str | None = None) -> str:
        env = (oanda_env or self._oanda_env or "practice").strip().lower()
        return "https://api-fxtrade.oanda.com/v3" if env == "live" else "https://api-fxpractice.oanda.com/v3"

    def execute_trade(
        self,
        instrument: str,
        direction: str,
        take_profit: float | None,
        stop_loss: float | None,
        units: int | None = None,
        oanda_token: str | None = None,
        oanda_account_id: str | None = None,
        oanda_env: str | None = None,
        allow_fallback_override: bool = False,
    ) -> dict:
        """Place a market order in OANDA using the same TP/SL shape as the knowledgebase."""
        instrument = (instrument or "").strip().upper()
        direction = (direction or "").strip().upper()

        resolved_token = (oanda_token or self._oanda_token or "").strip()
        resolved_account_id = (oanda_account_id or self._oanda_account_id or "").strip()
        resolved_env = (oanda_env or self._oanda_env or "practice").strip().lower()

        if not resolved_token:
            return {"success": False, "error": "Missing OANDA_API_TOKEN"}
        if not resolved_account_id:
            return {"success": False, "error": "Missing OANDA_ACCOUNT_ID"}
        if direction not in ("BUY", "SELL"):
            return {"success": False, "error": "Direction must be BUY or SELL"}
        if not instrument:
            return {"success": False, "error": "Instrument is required"}
        if take_profit is None or stop_loss is None:
            return {"success": False, "error": "Both take_profit and stop_loss are required"}

        # Server-side safety guardrails: trust only the latest AI decision,
        # not client-provided direction/TP/SL.
        symbol_view = self.get_symbol_view(instrument)
        if not symbol_view.get("success"):
            return {"success": False, "error": "Unable to validate current signal"}

        validated_direction = (symbol_view.get("decision", {}).get("direction") or "").strip().upper()
        if validated_direction not in ("BUY", "SELL"):
            return {
                "success": False,
                "error": "Current signal is not tradable (HOLD/unknown)",
            }
        if direction != validated_direction:
            return {
                "success": False,
                "error": f"Direction mismatch. Latest AI direction is {validated_direction}.",
            }

        technical = symbol_view.get("technical", {})
        model_used = bool(technical.get("model_used"))
        model_confidence = float(technical.get("confidence") or 0.0)
        if model_used and model_confidence < self._min_model_confidence_to_trade:
            return {
                "success": False,
                "error": (
                    f"Model confidence {model_confidence:.2f} is below required threshold "
                    f"{self._min_model_confidence_to_trade:.2f}."
                ),
            }
        fallback_allowed = self._allow_fallback_trades or bool(allow_fallback_override)
        if not model_used and not fallback_allowed:
            return {
                "success": False,
                "error": (
                    "Model prediction unavailable; fallback trades are disabled by policy. "
                    "Enable fallback override to proceed for this trade."
                ),
            }

        validated_tp = symbol_view.get("ai_take_profit")
        validated_sl = symbol_view.get("ai_stop_loss")
        if validated_tp is None or validated_sl is None:
            return {"success": False, "error": "Validated AI TP/SL are unavailable"}

        market = self._compute_market_status()
        if not market.get("is_open"):
            return {"success": False, "error": "Market is currently closed"}

        size = abs(units if units is not None else self._base_units)
        signed_units = size if direction == "BUY" else -size

        precision = self._price_precision(instrument)
        tp_value = round(float(validated_tp), precision)
        sl_value = round(float(validated_sl), precision)

        payload = {
            "order": {
                "units": str(signed_units),
                "instrument": instrument,
                "type": "MARKET",
                "timeInForce": "FOK",
                "positionFill": "DEFAULT",
                "takeProfitOnFill": {"price": str(tp_value)},
                "stopLossOnFill": {"price": str(sl_value)},
            }
        }

        url = f"{self._base_url(resolved_env)}/accounts/{resolved_account_id}/orders"
        req = Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {resolved_token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )

        try:
            with urlopen(req, timeout=12) as response:
                body = json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            message = "OANDA request failed"
            try:
                details = json.loads(error.read().decode("utf-8"))
                message = details.get("errorMessage") or details.get("message") or message
            except Exception:
                pass
            return {"success": False, "error": message}
        except (URLError, TimeoutError, ValueError):
            return {"success": False, "error": "Unable to reach OANDA API"}

        order_fill = body.get("orderFillTransaction", {})
        return {
            "success": True,
            "instrument": instrument,
            "direction": direction,
            "units": signed_units,
            "take_profit": tp_value,
            "stop_loss": sl_value,
            "order_id": order_fill.get("id") or body.get("orderCreateTransaction", {}).get("id"),
        }

    def get_account_profile(
        self,
        oanda_token: str | None = None,
        oanda_account_id: str | None = None,
        oanda_env: str | None = None,
    ) -> dict:
        """Fetch account summary and open trades for UI profile panel."""
        resolved_token = (oanda_token or self._oanda_token or "").strip()
        resolved_account_id = (oanda_account_id or self._oanda_account_id or "").strip()
        resolved_env = (oanda_env or self._oanda_env or "practice").strip().lower()

        if not resolved_token:
            return {"success": False, "error": "Missing OANDA_API_TOKEN"}
        if not resolved_account_id:
            return {"success": False, "error": "Missing OANDA_ACCOUNT_ID"}

        base_url = self._base_url(resolved_env)
        summary_url = f"{base_url}/accounts/{resolved_account_id}/summary"
        open_trades_url = f"{base_url}/accounts/{resolved_account_id}/openTrades"
        headers = {
            "Authorization": f"Bearer {resolved_token}",
            "Content-Type": "application/json",
        }

        try:
            with urlopen(Request(summary_url, headers=headers, method="GET"), timeout=12) as response:
                summary_payload = json.loads(response.read().decode("utf-8"))
            with urlopen(Request(open_trades_url, headers=headers, method="GET"), timeout=12) as response:
                open_trades_payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            message = "OANDA request failed"
            try:
                details = json.loads(error.read().decode("utf-8"))
                message = details.get("errorMessage") or details.get("message") or message
            except Exception:
                pass
            return {"success": False, "error": message}
        except (URLError, TimeoutError, ValueError):
            return {"success": False, "error": "Unable to reach OANDA API"}

        account = summary_payload.get("account", {})
        open_trades = open_trades_payload.get("trades", [])

        simplified_trades = []
        for trade in open_trades[:30]:
            simplified_trades.append({
                "id": trade.get("id"),
                "instrument": trade.get("instrument"),
                "current_units": trade.get("currentUnits"),
                "price": trade.get("price"),
                "unrealized_pl": trade.get("unrealizedPL"),
                "open_time": trade.get("openTime"),
                "take_profit": (trade.get("takeProfitOrder") or {}).get("price"),
                "stop_loss": (trade.get("stopLossOrder") or {}).get("price"),
            })

        return {
            "success": True,
            "account": {
                "id": account.get("id"),
                "alias": account.get("alias"),
                "currency": account.get("currency"),
                "balance": account.get("balance"),
                "nav": account.get("NAV"),
                "margin_used": account.get("marginUsed"),
                "margin_available": account.get("marginAvailable"),
                "open_trade_count": account.get("openTradeCount"),
                "unrealized_pl": account.get("unrealizedPL"),
                "environment": resolved_env,
            },
            "open_trades": simplified_trades,
        }

    def close_trade(
        self,
        trade_id: str,
        oanda_token: str | None = None,
        oanda_account_id: str | None = None,
        oanda_env: str | None = None,
    ) -> dict:
        """Close an existing open trade by trade ID."""
        resolved_token = (oanda_token or self._oanda_token or "").strip()
        resolved_account_id = (oanda_account_id or self._oanda_account_id or "").strip()
        resolved_env = (oanda_env or self._oanda_env or "practice").strip().lower()
        trade_id = (trade_id or "").strip()

        if not resolved_token:
            return {"success": False, "error": "Missing OANDA_API_TOKEN"}
        if not resolved_account_id:
            return {"success": False, "error": "Missing OANDA_ACCOUNT_ID"}
        if not trade_id:
            return {"success": False, "error": "trade_id is required"}

        url = f"{self._base_url(resolved_env)}/accounts/{resolved_account_id}/trades/{trade_id}/close"
        req = Request(
            url,
            data=b"{}",
            headers={
                "Authorization": f"Bearer {resolved_token}",
                "Content-Type": "application/json",
            },
            method="PUT",
        )

        try:
            with urlopen(req, timeout=12) as response:
                body = json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            message = "OANDA request failed"
            try:
                details = json.loads(error.read().decode("utf-8"))
                message = details.get("errorMessage") or details.get("message") or message
            except Exception:
                pass
            return {"success": False, "error": message}
        except (URLError, TimeoutError, ValueError):
            return {"success": False, "error": "Unable to reach OANDA API"}

        fill = body.get("orderFillTransaction", {})
        return {
            "success": True,
            "trade_id": trade_id,
            "order_id": fill.get("orderID") or body.get("orderCreateTransaction", {}).get("id"),
            "realized_pl": fill.get("pl"),
        }

    def update_trade_orders(
        self,
        trade_id: str,
        instrument: str,
        take_profit: float | None,
        stop_loss: float | None,
        oanda_token: str | None = None,
        oanda_account_id: str | None = None,
        oanda_env: str | None = None,
    ) -> dict:
        """Update TP/SL on an open trade."""
        resolved_token = (oanda_token or self._oanda_token or "").strip()
        resolved_account_id = (oanda_account_id or self._oanda_account_id or "").strip()
        resolved_env = (oanda_env or self._oanda_env or "practice").strip().lower()
        trade_id = (trade_id or "").strip()
        instrument = (instrument or "").strip().upper()

        if not resolved_token:
            return {"success": False, "error": "Missing OANDA_API_TOKEN"}
        if not resolved_account_id:
            return {"success": False, "error": "Missing OANDA_ACCOUNT_ID"}
        if not trade_id:
            return {"success": False, "error": "trade_id is required"}
        if take_profit is None and stop_loss is None:
            return {"success": False, "error": "At least one of take_profit or stop_loss is required"}

        precision = self._price_precision(instrument) if instrument else 5
        payload: dict[str, dict[str, str]] = {}
        if take_profit is not None:
            payload["takeProfit"] = {
                "timeInForce": "GTC",
                "price": str(round(float(take_profit), precision)),
            }
        if stop_loss is not None:
            payload["stopLoss"] = {
                "timeInForce": "GTC",
                "price": str(round(float(stop_loss), precision)),
            }

        url = f"{self._base_url(resolved_env)}/accounts/{resolved_account_id}/trades/{trade_id}/orders"
        req = Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {resolved_token}",
                "Content-Type": "application/json",
            },
            method="PUT",
        )

        try:
            with urlopen(req, timeout=12) as response:
                body = json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            message = "OANDA request failed"
            try:
                details = json.loads(error.read().decode("utf-8"))
                message = details.get("errorMessage") or details.get("message") or message
            except Exception:
                pass
            return {"success": False, "error": message}
        except (URLError, TimeoutError, ValueError):
            return {"success": False, "error": "Unable to reach OANDA API"}

        return {
            "success": True,
            "trade_id": trade_id,
            "take_profit": payload.get("takeProfit", {}).get("price"),
            "stop_loss": payload.get("stopLoss", {}).get("price"),
            "details": body,
        }

    def _price_precision(self, symbol: str) -> int:
        return 3 if symbol.endswith("JPY") else 5

    def _pip_value(self, symbol: str) -> float:
        return 0.01 if symbol.endswith("JPY") else 0.0001

    def _default_seed(self, symbol: str) -> float:
        if symbol.endswith("JPY"):
            return 150.0
        if symbol.startswith("XAU"):
            return 2300.0
        return 1.10

    def _can_use_hf_model(self) -> bool:
        return bool(self._hf_api and hf_hub_download and np is not None and pd is not None)

    def _find_latest_run(self, instrument: str) -> str | None:
        if not self._hf_api:
            return None

        prefix = f"runs/{instrument}/"
        try:
            files = self._hf_api.list_repo_files(self._hf_repo_id)
        except Exception:
            return None

        run_dirs = sorted(
            {
                path.split("/")[2]
                for path in files
                if path.startswith(prefix) and path.count("/") >= 3
            }
        )
        return run_dirs[-1] if run_dirs else None

    def _load_model_assets(self, instrument: str) -> tuple[Any, Any] | None:
        if instrument in self._model_cache:
            return self._model_cache[instrument]
        if instrument in self._model_failures:
            return None
        if not self._can_use_hf_model():
            return None

        run_dir = self._find_latest_run(instrument)
        if not run_dir:
            self._model_failures.add(instrument)
            return None

        model_loader = _resolve_load_model()
        if not model_loader:
            self._model_failures.add(instrument)
            return None

        base = f"runs/{instrument}/{run_dir}"
        try:
            model_path = hf_hub_download(
                repo_id=self._hf_repo_id,
                filename=f"{base}/model.keras",
                token=self._hf_token or None,
            )
            scaler_path = hf_hub_download(
                repo_id=self._hf_repo_id,
                filename=f"{base}/scaler.pkl",
                token=self._hf_token or None,
            )
            model = model_loader(model_path)
            with open(scaler_path, "rb") as scaler_file:
                scaler = pickle.load(scaler_file)
        except Exception:
            self._model_failures.add(instrument)
            return None

        self._model_cache[instrument] = (model, scaler)
        return model, scaler

    def _prepare_features(self, closes: list[float]) -> Any:
        if pd is None:
            return None

        frame = pd.DataFrame({"adj_close": closes})
        delta = frame["adj_close"].diff()
        gain = delta.clip(lower=0).rolling(14).mean()
        loss = -delta.clip(upper=0).rolling(14).mean()
        rs = gain / loss

        frame["RSI"] = 100 - (100 / (1 + rs))
        frame["SMA_50"] = frame["adj_close"].rolling(50).mean()
        frame["EMA_50"] = frame["adj_close"].ewm(span=50, adjust=False).mean()
        mid = frame["adj_close"].rolling(20).mean()
        std = frame["adj_close"].rolling(20).std()
        frame["BB_Mid"] = mid
        frame["BB_Upper"] = mid + 2 * std
        frame["BB_Lower"] = mid - 2 * std

        frame = frame.dropna()
        if frame.empty:
            return None
        return frame

    def _predict_with_hf_model(self, instrument: str, closes: list[float]) -> float | None:
        if len(closes) < self._sequence_length + 50:
            return None

        assets = self._load_model_assets(instrument)
        if not assets or np is None:
            return None
        model, scaler = assets

        frame = self._prepare_features(closes)
        if frame is None or len(frame) < self._sequence_length:
            return None

        try:
            feature_values = frame[self._feature_columns]
            scaled = scaler.transform(feature_values)
            x = np.expand_dims(scaled[-self._sequence_length :], axis=0)
            pred_scaled = float(model.predict(x, verbose=0)[0][0])
            dummy = np.zeros((1, len(self._feature_columns)))
            dummy[0, 0] = pred_scaled
            predicted = float(scaler.inverse_transform(dummy)[0, 0])
        except Exception:
            return None

        return predicted

    def _classify_by_prediction(self, symbol: str, current: float, predicted: float) -> tuple[str, float, float]:
        pip = self._pip_value(symbol)
        move_pips = (predicted - current) / pip
        threshold = max(1.0, self._min_trade_pips)
        confidence = min(0.99, abs(move_pips) / (threshold * 2))

        if move_pips >= threshold:
            return "BUY", confidence, move_pips
        if move_pips <= -threshold:
            return "SELL", confidence, move_pips
        return "HOLD", confidence, move_pips

    def _build_trade_levels(self, symbol: str, current: float, predicted: float, direction: str) -> tuple[float | None, float | None]:
        """Build TP/SL using the same shape as the knowledgebase trading logic."""
        if direction not in ("BUY", "SELL"):
            return None, None

        move = abs(predicted - current)
        if move == 0:
            return None, None

        sl_distance = move / 2
        if direction == "BUY":
            sl_price = current - sl_distance
            tp_price = predicted
        else:
            sl_price = current + sl_distance
            tp_price = predicted

        precision = self._price_precision(symbol)
        return round(sl_price, precision), round(tp_price, precision)

    def _build_sl_tp_for_direction(
        self, symbol: str, current_price: float, predicted_price: float | None, final_direction: str
    ) -> tuple[float | None, float | None]:
        """Recalculate SL/TP always honouring the combined AI direction.

        Unlike _build_trade_levels, this method ensures BUY always places TP above
        entry and SL below, and SELL always places TP below entry and SL above —
        regardless of whether the HF model's predicted price points the same way.
        """
        if final_direction not in ("BUY", "SELL"):
            return None, None
        if predicted_price is None:
            return None, None

        move = abs(predicted_price - current_price)
        if move == 0:
            return None, None

        sl_distance = move / 2
        precision = self._price_precision(symbol)

        if final_direction == "BUY":
            sl_price = current_price - sl_distance
            tp_price = current_price + move
        else:  # SELL
            sl_price = current_price + sl_distance
            tp_price = current_price - move

        return round(sl_price, precision), round(tp_price, precision)

    def _build_fallback_sl_tp(self, symbol: str, current_price: float, final_direction: str) -> tuple[float | None, float | None]:
        """Fallback risk model when no predicted price is available.

        Uses fixed TP distance in pips and SL as a ratio of TP distance.
        This ensures BUY/SELL decisions are always accompanied by executable
        risk levels instead of N/A.
        """
        if final_direction not in ("BUY", "SELL"):
            return None, None

        pip = self._pip_value(symbol)
        tp_distance = max(1.0, self._fallback_trade_pips) * pip
        sl_distance = max(pip, tp_distance * max(0.1, self._fallback_sl_ratio))
        precision = self._price_precision(symbol)

        if final_direction == "BUY":
            sl_price = current_price - sl_distance
            tp_price = current_price + tp_distance
        else:  # SELL
            sl_price = current_price + sl_distance
            tp_price = current_price - tp_distance

        return round(sl_price, precision), round(tp_price, precision)

    def _compute_market_status(self) -> dict:
        now = datetime.now(timezone.utc)
        weekday = now.weekday()  # Monday=0 ... Sunday=6
        open_hour_utc = 21

        is_open = (
            weekday in (0, 1, 2, 3)
            or (weekday == 4 and now.hour < open_hour_utc)
            or (weekday == 6 and now.hour >= open_hour_utc)
        )

        if is_open:
            # Next close is Friday 21:00 UTC.
            days_until_friday = (4 - weekday) % 7
            next_close = (now + timedelta(days=days_until_friday)).replace(
                hour=open_hour_utc, minute=0, second=0, microsecond=0
            )
            if next_close <= now:
                next_close = next_close + timedelta(days=7)
            return {
                "is_open": True,
                "label": "FOREX MARKET OPEN",
                "next_transition_label": "Closes",
                "next_transition_utc": next_close.isoformat(),
            }

        # Market closed. Next open is Sunday 21:00 UTC.
        days_until_sunday = (6 - weekday) % 7
        next_open = (now + timedelta(days=days_until_sunday)).replace(
            hour=open_hour_utc, minute=0, second=0, microsecond=0
        )
        if next_open <= now:
            next_open = next_open + timedelta(days=7)

        return {
            "is_open": False,
            "label": "FOREX MARKET CLOSED",
            "next_transition_label": "Opens",
            "next_transition_utc": next_open.isoformat(),
        }

    def _fetch_oanda_candles(self, instrument: str) -> list[float]:
        if not self._oanda_token:
            return []

        params = urlencode({"granularity": self._granularity, "count": self._candle_count, "price": "M"})
        url = f"{self._base_url()}/instruments/{instrument}/candles?{params}"
        req = Request(
            url,
            headers={
                "Authorization": f"Bearer {self._oanda_token}",
                "Content-Type": "application/json",
            },
            method="GET",
        )

        try:
            with urlopen(req, timeout=8) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, ValueError):
            return []

        candles = payload.get("candles", [])
        closes = []
        for candle in candles:
            mid = candle.get("mid", {})
            close_price = mid.get("c")
            if close_price is None:
                continue
            try:
                closes.append(float(close_price))
            except (TypeError, ValueError):
                continue
        return closes

    def _build_single_snapshot(self, instrument: str) -> dict:
        market_status = self._compute_market_status()
        market_is_open = bool(market_status.get("is_open"))
        closes = self._fetch_oanda_candles(instrument)
        if len(closes) >= 20:
            return self._snapshot_from_candles(instrument, closes)
        return self._simulate_snapshot(instrument, market_is_open)

    def _search_query_for_instrument(self, instrument: str) -> str:
        base = instrument.replace("_", "/")
        return f"{base} forex news sentiment macroeconomic outlook"

    def _marketwatch_query_for_instrument(self, instrument: str) -> str:
        base = instrument.replace("_", "/")
        return f"site:marketwatch.com {base} forex news"

    def _serper_search(self, query: str, num_results: int = 8) -> dict:
        payload = {
            "q": query,
            "num": num_results,
            "tbs": self._serper_recency,
            "hl": "en",
            "gl": "us",
        }
        req = Request(
            "https://google.serper.dev/search",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "X-API-KEY": self._serper_api_key,
                "Content-Type": "application/json",
            },
            method="POST",
        )

        with urlopen(req, timeout=12) as response:
            return json.loads(response.read().decode("utf-8"))

    def _extract_serper_items(self, payload: dict, source_tag: str, limit: int = 8) -> list[dict]:
        items: list[dict] = []
        for section in ("news", "organic"):
            for row in payload.get(section, [])[:limit]:
                title = (row.get("title") or "").strip()
                snippet = (row.get("snippet") or "").strip()
                link = (row.get("link") or "").strip()
                published = (row.get("date") or row.get("publishedDate") or "").strip()
                if not title:
                    continue
                items.append({
                    "title": title,
                    "snippet": snippet,
                    "link": link,
                    "published": published,
                    "source": source_tag if source_tag else section,
                })
                if len(items) >= limit:
                    break
            if len(items) >= limit:
                break
        return items

    def _dedupe_items_by_link_title(self, items: list[dict], limit: int = 8) -> list[dict]:
        deduped: list[dict] = []
        seen: set[str] = set()
        for row in items:
            key = (row.get("link") or row.get("title") or "").strip().lower()
            if not key or key in seen:
                continue
            seen.add(key)
            deduped.append(row)
            if len(deduped) >= limit:
                break
        return deduped

    def _search_web_agent(self, instrument: str) -> dict:
        if not self._serper_api_key:
            return {
                "ok": False,
                "error": "SERPER_API_KEY is not configured",
                "items": [],
            }

        try:
            broad_payload = self._serper_search(self._search_query_for_instrument(instrument), num_results=8)
            marketwatch_payload = self._serper_search(self._marketwatch_query_for_instrument(instrument), num_results=4)
        except (HTTPError, URLError, TimeoutError, ValueError):
            return {
                "ok": False,
                "error": "Serper request failed",
                "items": [],
            }

        broad_items = self._extract_serper_items(broad_payload, source_tag="serper", limit=8)
        marketwatch_items = self._extract_serper_items(marketwatch_payload, source_tag="marketwatch", limit=4)

        # Keep MarketWatch items first, then fill remaining slots with broad results.
        items = self._dedupe_items_by_link_title(marketwatch_items + broad_items, limit=8)

        return {
            "ok": True,
            "error": None,
            "items": items,
        }

    def _call_finbert(self, text: str) -> dict | None:
        """Score a single text snippet via ProsusAI/finbert on HF Inference API.

        Returns a dict like {'positive': 0.85, 'negative': 0.08, 'neutral': 0.07}
        or None on failure.
        """
        if not self._hf_token:
            return None

        # Truncate to 512 chars — FinBERT is a BERT model, 512 token limit.
        safe_text = text[:512]
        endpoint = "https://router.huggingface.co/hf-inference/models/ProsusAI/finbert"
        req = Request(
            endpoint,
            data=json.dumps({"inputs": safe_text}).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self._hf_token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(req, timeout=15) as response:
                raw = json.loads(response.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, ValueError):
            return None

        # The API returns [[{label, score}, ...]] (list of list of dicts)
        if isinstance(raw, list) and raw:
            inner = raw[0] if isinstance(raw[0], list) else raw
            scores: dict[str, float] = {}
            for item in inner:
                label = str(item.get("label") or "").lower()
                score = float(item.get("score") or 0.0)
                scores[label] = score
            if "positive" in scores or "negative" in scores or "neutral" in scores:
                return scores
        return None

    def _finbert_score_to_float(self, scores: dict) -> float:
        """Convert FinBERT label-score dict to a float in [-1, 1]."""
        pos = scores.get("positive", 0.0)
        neg = scores.get("negative", 0.0)
        return round(max(-1.0, min(1.0, pos - neg)), 3)

    def _heuristic_sentiment(self, joined_text: str) -> float:
        positive_words = {
            "growth", "rally", "strong", "bullish", "upside", "improves", "beat", "surge", "optimism"
        }
        negative_words = {
            "recession", "weak", "bearish", "downside", "risk", "miss", "drop", "slump", "concern"
        }
        words = [w.strip(".,:;!?()[]{}\"'").lower() for w in joined_text.split()]
        pos = sum(1 for word in words if word in positive_words)
        neg = sum(1 for word in words if word in negative_words)
        total = max(1, pos + neg)
        return max(-1.0, min(1.0, (pos - neg) / total))

    def _analysis_agent(self, instrument: str, web_data: dict) -> dict:
        items = web_data.get("items", [])
        if not items:
            return {
                "summary": "No fresh web signals available for analysis.",
                "sentiment_score": 0.0,
                "sentiment_label": "NEUTRAL",
                "key_points": [],
            }

        # Score each headline+snippet individually with FinBERT, then average.
        per_scores: list[float] = []
        for row in items[:6]:
            text = f"{row.get('title', '')}. {row.get('snippet', '')}".strip()
            if not text:
                continue
            finbert_result = self._call_finbert(text)
            if finbert_result is not None:
                per_scores.append(self._finbert_score_to_float(finbert_result))

        if per_scores:
            avg_score = round(sum(per_scores) / len(per_scores), 3)
            method = "FinBERT financial sentiment model"
        else:
            # Fallback: keyword heuristic if FinBERT is unavailable (no HF token, network error, etc.)
            joined = " ".join(
                f"{row.get('title', '')} {row.get('snippet', '')}".strip()
                for row in items[:6]
            )
            avg_score = self._heuristic_sentiment(joined)
            method = "keyword heuristic (FinBERT unavailable)"

        label = "BULLISH" if avg_score >= 0.2 else ("BEARISH" if avg_score <= -0.2 else "NEUTRAL")

        # Build a concise human-readable summary from the top 3 headlines.
        top_titles = [row.get("title", "").strip() for row in items[:3] if row.get("title")]
        if avg_score >= 0.2:
            tone = "predominantly bullish"
        elif avg_score <= -0.2:
            tone = "predominantly bearish"
        else:
            tone = "mixed / neutral"
        summary = (
            f"Current {instrument.replace('_', '/')} news sentiment is {tone} "
            f"(score {avg_score:+.2f}, via {method}). "
            f"Key headlines: {'; '.join(top_titles[:3]) if top_titles else 'N/A'}."
        )

        key_points = [row.get("title", "") for row in items[:3]]

        return {
            "summary": summary,
            "sentiment_score": avg_score,
            "sentiment_label": label,
            "key_points": key_points,
        }


    def _decision_agent(self, technical: dict, analysis: dict) -> dict:
        technical_direction = technical.get("predicted_direction") or technical.get("signal") or "HOLD"
        sentiment_score = float(analysis.get("sentiment_score") or 0.0)
        technical_confidence = float(technical.get("confidence") or 0.0)
        technical_confidence = max(0.0, min(1.0, technical_confidence))
        model_used = bool(technical.get("model_used"))

        # If no model prediction is available, do not allow directional technical
        # score to dominate the decision.
        effective_technical_confidence = technical_confidence if model_used else 0.0

        technical_score_map = {
            "BUY": 0.6,
            "SELL": -0.6,
            "HOLD": 0.0,
        }
        technical_score = technical_score_map.get(technical_direction, 0.0)

        # Mode A (default): collect decision from each model run directly.
        # Mode B (legacy): use weighted technical/sentiment blend.
        if self._decision_mode == "model_run":
            if model_used:
                direction = technical_direction if technical_direction in ("BUY", "SELL", "HOLD") else "HOLD"
                # Confidence-signed score just for transparency in UI.
                combined_score = technical_score * effective_technical_confidence
                technical_component = combined_score
                sentiment_component = sentiment_score * 0.0
                reasons = [
                    (
                        f"Decision source: model run output ({technical_direction}) "
                        f"with confidence {technical_confidence:.2f}."
                    ),
                    (
                        f"Model-run score: {combined_score:+.2f} "
                        f"(direction score {technical_score:+.2f} x confidence {effective_technical_confidence:.2f})."
                    ),
                    (
                        f"News sentiment context: {analysis.get('sentiment_label', 'NEUTRAL')} ({sentiment_score:+.2f})."
                    ),
                    "Sentiment is informational in model_run mode and does not override the model-run direction.",
                ]
            else:
                # No model run available: sentiment-only fallback to avoid misleading model-based decisions.
                if sentiment_score >= 0.25:
                    direction = "BUY"
                elif sentiment_score <= -0.25:
                    direction = "SELL"
                else:
                    direction = "HOLD"
                technical_component = 0.0
                sentiment_component = sentiment_score
                combined_score = sentiment_score
                reasons = [
                    "Decision source: sentiment fallback (model run unavailable).",
                    f"News sentiment: {analysis.get('sentiment_label', 'NEUTRAL')} ({sentiment_score:+.2f}).",
                    f"Fallback score: {combined_score:+.2f}.",
                ]
        else:
            technical_component = technical_score * 0.7 * effective_technical_confidence
            sentiment_component = sentiment_score * 0.3
            combined_score = technical_component + sentiment_component

            if combined_score >= 0.25:
                direction = "BUY"
            elif combined_score <= -0.25:
                direction = "SELL"
            else:
                direction = "HOLD"

            reasons = [
                (
                    f"Technical model direction: {technical_direction} "
                    f"(model confidence: {technical_confidence:.2f}, model used: {'yes' if model_used else 'no'})."
                ),
                (
                    f"Technical contribution: {technical_component:+.2f} "
                    f"(direction score {technical_score:+.2f} x weight 0.70 x effective confidence {effective_technical_confidence:.2f})."
                ),
                (
                    f"News sentiment: {analysis.get('sentiment_label', 'NEUTRAL')} ({sentiment_score:+.2f}); "
                    f"sentiment contribution: {sentiment_component:+.2f} (x weight 0.30)."
                ),
                f"Combined score: {combined_score:+.2f}.",
            ]

            if not model_used:
                reasons.append("Technical model output unavailable; decision leans more on sentiment until model prediction is available.")

        return {
            "direction": direction,
            "combined_score": round(combined_score, 2),
            "technical_confidence": round(technical_confidence, 2),
            "technical_component": round(technical_component, 2),
            "sentiment_component": round(sentiment_component, 2),
            "reasons": reasons,
        }

    def get_symbol_view(self, symbol: str) -> dict:
        instrument = (symbol or "").strip().upper()
        if instrument not in self._instruments:
            return {
                "success": False,
                "error": "Unsupported instrument",
            }

        now = datetime.now(timezone.utc)
        cached = self._analysis_cache.get(instrument)
        if cached:
            cached_at, cached_payload = cached
            age = (now - cached_at).total_seconds()
            if age < self._analysis_cache_seconds:
                return cached_payload

        with self._lock:
            technical = self._build_single_snapshot(instrument)
            web_data = self._search_web_agent(instrument)
            analysis = self._analysis_agent(instrument, web_data)
            decision = self._decision_agent(technical, analysis)

            current_price = float(technical.get("price") or 0)
            predicted_price = technical.get("predicted_price")
            if predicted_price is not None:
                predicted_price = float(predicted_price)
            final_direction = decision["direction"]
            ai_levels_source = "model_prediction"
            ai_stop_loss, ai_take_profit = self._build_sl_tp_for_direction(
                instrument, current_price, predicted_price, final_direction
            )
            if (ai_stop_loss is None or ai_take_profit is None) and final_direction in ("BUY", "SELL"):
                ai_stop_loss, ai_take_profit = self._build_fallback_sl_tp(instrument, current_price, final_direction)
                if ai_stop_loss is not None and ai_take_profit is not None:
                    ai_levels_source = "fallback_pips"
                else:
                    ai_levels_source = "unavailable"
            if ai_levels_source == "fallback_pips":
                decision.setdefault("reasons", []).append(
                    "SL/TP derived from fallback pip risk model because model predicted price was unavailable."
                )

            payload = {
                "success": True,
                "instrument": instrument,
                "generated_at": now.isoformat(),
                # UI guidance window: how long users should treat the signal as fresh.
                "signal_ttl_seconds": self._signal_validity_seconds,
                "signal_valid_until": (now + timedelta(seconds=self._signal_validity_seconds)).isoformat(),
                # Backend refresh window: when this result should be recomputed.
                "refresh_ttl_seconds": self._analysis_cache_seconds,
                "refresh_after": (now + timedelta(seconds=self._analysis_cache_seconds)).isoformat(),
                "decision_mode": self._decision_mode,
                # SL/TP recalculated from the combined AI direction — these are the
                # authoritative values the UI should use for trade execution.
                "ai_stop_loss": ai_stop_loss,
                "ai_take_profit": ai_take_profit,
                "ai_levels_source": ai_levels_source,
                "technical": {
                    "price": technical.get("price"),
                    "change": technical.get("change"),
                    "signal": technical.get("signal"),
                    "predicted_direction": technical.get("predicted_direction"),
                    "model_used": technical.get("model_used"),
                    "confidence": technical.get("confidence"),
                    "predicted_move_pips": technical.get("predicted_move_pips"),
                    "predicted_price": predicted_price,
                    "stop_loss": technical.get("stop_loss"),
                    "take_profit": technical.get("take_profit"),
                },
                "web_search": {
                    "status": "ok" if web_data.get("ok") else "failed",
                    "error": web_data.get("error"),
                    "items": web_data.get("items", [])[:5],
                },
                "analysis": analysis,
                "decision": decision,
            }

            self._analysis_cache[instrument] = (now, payload)
            return payload

    def _snapshot_from_candles(self, symbol: str, closes: list[float]) -> dict:
        latest = closes[-1]
        previous = closes[-2] if len(closes) > 1 else closes[-1]
        change_pct = ((latest - previous) / previous) * 100 if previous else 0.0
        precision = self._price_precision(symbol)

        signal = self._classify_signal(closes)
        model_used = False
        confidence = 0.0
        predicted_price = None
        predicted_pips = None
        predicted_direction = signal
        stop_loss = None
        take_profit = None

        predicted = self._predict_with_hf_model(symbol, closes)
        if predicted is not None:
            signal, confidence, predicted_pips = self._classify_by_prediction(symbol, latest, predicted)
            predicted_price = predicted
            model_used = True
            predicted_direction = "BUY" if predicted > latest else ("SELL" if predicted < latest else "HOLD")
            stop_loss, take_profit = self._build_trade_levels(symbol, latest, predicted, predicted_direction)

        return {
            "symbol": symbol,
            "price": round(latest, precision),
            "change": f"{change_pct:+.2f}%",
            "signal": signal,
            "predicted_direction": predicted_direction,
            "confidence": round(confidence, 2),
            "model_used": model_used,
            "predicted_price": round(predicted_price, precision) if predicted_price is not None else None,
            "predicted_move_pips": round(predicted_pips, 1) if predicted_pips is not None else None,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
        }

    def _simulate_snapshot(self, symbol: str, market_is_open: bool) -> dict:
        if symbol not in self._symbols:
            seed = self._default_seed(symbol)
            self._symbols[symbol] = SymbolState(symbol, seed, deque(maxlen=120))
            for _ in range(60):
                seeded = seed * (1 + random.uniform(-0.002, 0.002))
                self._symbols[symbol].history.append(seeded)
            self._symbols[symbol].price = self._symbols[symbol].history[-1]

        state = self._symbols[symbol]
        previous = state.price
        if market_is_open:
            latest = self._next_tick(previous)
            state.price = latest
            state.history.append(latest)
        else:
            # Keep simulated values stable while market is closed.
            latest = previous

        pct_change = ((latest - previous) / previous) * 100 if previous else 0.0
        signal = self._classify_signal(list(state.history))
        precision = self._price_precision(symbol)

        return {
            "symbol": symbol,
            "price": round(latest, precision),
            "change": f"{pct_change:+.2f}%",
            "signal": signal,
            "predicted_direction": signal,
            "confidence": 0.0,
            "model_used": False,
            "predicted_price": None,
            "predicted_move_pips": None,
            "stop_loss": None,
            "take_profit": None,
        }

    def get_snapshot(self) -> dict:
        with self._lock:
            stocks = []
            buy_count = 0
            sell_count = 0
            hold_count = 0
            live_rows = 0
            model_rows = 0
            market_status = self._compute_market_status()
            market_is_open = bool(market_status.get("is_open"))

            for instrument in self._instruments:
                closes = self._fetch_oanda_candles(instrument)
                if len(closes) >= 20:
                    stock = self._snapshot_from_candles(instrument, closes)
                    live_rows += 1
                else:
                    stock = self._simulate_snapshot(instrument, market_is_open)

                signal = stock["signal"]
                if stock.get("model_used"):
                    model_rows += 1

                if signal == "BUY":
                    buy_count += 1
                elif signal == "SELL":
                    sell_count += 1
                else:
                    hold_count += 1

                stocks.append(stock)

            data_source = "simulated"
            if live_rows == len(self._instruments) and live_rows > 0:
                data_source = f"oanda-{self._oanda_env}"
            elif live_rows > 0:
                data_source = f"mixed-oanda-{self._oanda_env}"

            if model_rows == live_rows and model_rows > 0:
                data_source = f"hf-model-{self._oanda_env}"
            elif model_rows > 0:
                data_source = f"mixed-hf-model-{self._oanda_env}"

            model_active = model_rows > 0 and live_rows > 0

            return {
                "stocks": stocks,
                "summary": {
                    "total_scanned": len(stocks),
                    "buy_signals": buy_count,
                    "sell_signals": sell_count,
                    "hold_signals": hold_count,
                    "live_rows": live_rows,
                    "model_rows": model_rows,
                    "model_active": model_active,
                    "model_status_label": "MODEL ACTIVE" if model_active else "MODEL INACTIVE",
                    "data_source": data_source,
                    "market_status": market_status,
                    "last_updated_utc": datetime.now(timezone.utc).isoformat(),
                },
            }


scanner_service = RealTimeScannerService()
