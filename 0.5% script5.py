import MetaTrader5 as mt5
import time, os, psutil, json, sys
from datetime import datetime
from ctypes import windll
import logging

# === SETTINGS ===
LOSS_THRESHOLD = 0.50         # % loss allowed before lock
CHECK_INTERVAL = 5            # seconds between checks
LOCK_FILE = r"C:\cr5\lock.txt"
LOSS_TRACK_FILE = r"C:\cr5\daily_state.json"   # stores day-start equity per account/date
LOG_FILE = r"C:\cr5\watchdog_log.txt"
MT5_PROCESS = "terminal64.exe"
CLOSE_RETRY = 1

# === LOGGING ===
logging.basicConfig(
    filename=LOG_FILE,
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)
logging.info("=== Watchdog script started ===")

# === UTIL / UI ===
def popup_message(title, text):
    try:
        windll.user32.MessageBoxW(0, text, title, 0x40)
        logging.info("Popup shown: %s - %s", title, text)
    except Exception as e:
        logging.exception("Failed to show popup: %s", e)

# === LOCK ===
def set_lock(account_login):
    try:
        today = str(datetime.now().date())
        with open(LOCK_FILE, "w") as f:
            f.write(f"{today}|{account_login}")
        logging.info("Lock file written for date: %s account: %s", today, account_login)
    except Exception as e:
        logging.exception("Failed to write lock file: %s", e)

def is_locked(account_login):
    try:
        if os.path.exists(LOCK_FILE):
            with open(LOCK_FILE, "r") as f:
                content = f.read().strip()
            today = str(datetime.now().date())
            expected = f"{today}|{account_login}"
            if content == expected:
                logging.info("Account %s is locked for today: %s", account_login, today)
                return True
    except Exception as e:
        logging.exception("Error checking lock file: %s", e)
    return False

def reset_lock():
    try:
        if os.path.exists(LOCK_FILE):
            os.remove(LOCK_FILE)
            print("🔄 Lock reset successfully!")
            logging.info("Lock reset manually by user.")
        else:
            print("ℹ️ No lock file found to reset.")
    except Exception as e:
        logging.exception("Failed to reset lock: %s", e)

# === DAILY STATE ===
def load_day_start_equity(account_login):
    today = str(datetime.now().date())
    key = f"{today}|{account_login}"
    if os.path.exists(LOSS_TRACK_FILE):
        try:
            with open(LOSS_TRACK_FILE, "r") as f:
                data = json.load(f)
            val = data.get(key)
            if val is not None:
                return float(val)
        except Exception as e:
            logging.exception("Failed to load daily state file: %s", e)
    return None

def save_day_start_equity(account_login, start_equity):
    today = str(datetime.now().date())
    key = f"{today}|{account_login}"
    data = {}
    if os.path.exists(LOSS_TRACK_FILE):
        try:
            with open(LOSS_TRACK_FILE, "r") as f:
                data = json.load(f)
        except Exception:
            data = {}
    data[key] = float(start_equity)
    try:
        with open(LOSS_TRACK_FILE, "w") as f:
            json.dump(data, f)
        logging.info("Saved day start equity: %s for key: %s", start_equity, key)
    except Exception as e:
        logging.exception("Failed to save daily state: %s", e)

# === PROCESS CONTROL ===
def kill_mt5():
    try:
        found = False
        for proc in psutil.process_iter(['pid','name']):
            name = proc.info.get('name') or ''
            if MT5_PROCESS.lower() in name.lower():
                found = True
                try:
                    proc.terminate()
                    proc.wait(timeout=5)
                    logging.info("Terminated MT5 process pid=%s name=%s", proc.pid, name)
                except Exception:
                    try:
                        proc.kill()
                        logging.info("Killed MT5 process pid=%s name=%s", proc.pid, name)
                    except Exception as e:
                        logging.exception("Failed to kill MT5 process pid=%s name=%s: %s", proc.pid, name, e)
                print("⚠️ MT5 closed to prevent trading.")
        if not found:
            logging.info("No MT5 processes found to kill.")
    except Exception as e:
        logging.exception("Exception in kill_mt5: %s", e)

def close_all_trades():
    try:
        positions = mt5.positions_get()
        if not positions:
            logging.info("No open trades found.")
            print("No open trades found.")
            return True

        success_any = True
        for pos in positions:
            try:
                tick = mt5.symbol_info_tick(pos.symbol)
                if not tick:
                    logging.warning("No tick info for %s, skipping close.", pos.symbol)
                    success_any = False
                    continue

                price = tick.bid if pos.type == mt5.ORDER_TYPE_BUY else tick.ask
                order_type = mt5.ORDER_TYPE_SELL if pos.type == mt5.ORDER_TYPE_BUY else mt5.ORDER_TYPE_BUY

                request = {
                    "action": mt5.TRADE_ACTION_DEAL,
                    "symbol": pos.symbol,
                    "volume": pos.volume,
                    "type": order_type,
                    "position": pos.ticket,
                    "price": price,
                    "deviation": 20,
                    "type_time": mt5.ORDER_TIME_GTC,
                    "type_filling": mt5.ORDER_FILLING_IOC,
                    "comment": "Closed by watchdog"
                }

                attempt = 0
                while attempt <= CLOSE_RETRY:
                    result = mt5.order_send(request)
                    if result and getattr(result, "retcode", None) == mt5.TRADE_RETCODE_DONE:
                        print(f"✅ Closed {pos.symbol} (ticket {pos.ticket})")
                        break
                    else:
                        attempt += 1
                        time.sleep(1)
                else:
                    print(f"❌ Failed to close {pos.symbol}: {result}")
                    success_any = False

            except Exception as e:
                logging.exception("Exception while closing position %s: %s", getattr(pos, "ticket", "unknown"), e)
                success_any = False

        time.sleep(2)
        return success_any

    except Exception as e:
        logging.exception("Exception in close_all_trades: %s", e)
        return False

# === MAIN ===
def main():
    if not mt5.initialize():
        print("Initialize() failed")
        mt5.shutdown()
        raise SystemExit("MT5 initialize failed")

    account_info = mt5.account_info()
    if account_info is None:
        mt5.shutdown()
        raise SystemExit("Failed to get account info")

    acct_login = str(getattr(account_info, "login", None) or "unknown")

    # Load or set day-start equity
    day_start_equity = load_day_start_equity(acct_login)
    if day_start_equity is None:
        day_start_equity = float(account_info.equity)
        save_day_start_equity(acct_login, day_start_equity)

    # 🔹 Print daily summary
    loss_limit_value = day_start_equity * LOSS_THRESHOLD / 100
    print("\n📌 === DAILY LOSS MONITOR STARTED ===")
    print(f"📅 Date: {datetime.now().date()}")
    print(f"👤 Account: {acct_login}")
    print(f"💰 Day-start Equity: {day_start_equity:.2f}")
    print(f"⚠️ Daily Loss Limit: {LOSS_THRESHOLD:.2f}% = {loss_limit_value:.2f}\n")

    while True:
        if is_locked(acct_login):
            # 🔒 Keep MT5 closed as long as account is locked
            while True:
                still_running = False
                for proc in psutil.process_iter(['pid', 'name']):
                    if proc.info.get('name', '').lower() == MT5_PROCESS.lower():
                        kill_mt5()
                        still_running = True

                if not still_running:
                    pass  # MT5 not running, but keep watching

                print("🚫 MT5 blocked (locked for today).")
                time.sleep(5)  # check again every 5 sec

        account_info = mt5.account_info()
        if account_info is None:
            time.sleep(CHECK_INTERVAL)
            continue

        equity = float(account_info.equity)
        loss_value = day_start_equity - equity
        loss_percent = (loss_value / day_start_equity) * 100
        safe_left = loss_limit_value - loss_value

        # 🔹 Status printing
        print(f"🔄 Current Equity: {equity:.2f} | "
              f"Start: {day_start_equity:.2f} | "
              f"Loss: {loss_value:.2f} ({loss_percent:.2f}%) | "
              f"Remaining Safe: {safe_left:.2f}")

        if loss_percent >= LOSS_THRESHOLD:
            print("\n⛔ LOSS LIMIT REACHED!")
            print(f"📉 Lost {loss_value:.2f} ({loss_percent:.2f}%) from starting equity.")
            close_all_trades()
            set_lock(acct_login)
            kill_mt5()
            popup_message("MT5 Locked", f"Trading locked for today ({datetime.now().date()})")
            print(f"🔒 Account locked for {datetime.now().date()} (full day).")

            # 🔒 Enter permanent watchdog mode (keep MT5 closed)
            while True:
                still_running = False
                for proc in psutil.process_iter(['pid', 'name']):
                    if proc.info.get('name', '').lower() == MT5_PROCESS.lower():
                        kill_mt5()
                        still_running = True

                if not still_running:
                    pass

                print("🚫 MT5 blocked (locked for today).")
                time.sleep(5)

        time.sleep(CHECK_INTERVAL)

    mt5.shutdown()

# === ENTRY POINT ===
if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1].lower() == "reset":
        reset_lock()
        sys.exit()
    else:
        main()
