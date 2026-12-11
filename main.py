from fastapi import FastAPI, Request
from NorenRestApiPy.NorenApi import NorenApi
import hashlib
import logging
import threading
import os

logging.basicConfig(level=logging.INFO)
app = FastAPI()

# ==========================================
# 1. CREDENTIALS (From Render Environment Variables)
# ==========================================
CLIENT_ID   = os.getenv("SHOONYA_CLIENT_ID", "FA47800_U")   # Your Client ID (same as UID usually)
USER_ID     = os.getenv("SHOONYA_USER_ID", "FA47800_U")     # Your User ID (FA47800_U)
SECRET_CODE = os.getenv("SHOONYA_SECRET_CODE", "zAMqIepEzqf50fDdZRYiYfdaDEAiDdQbp09xfZfCC428qnCCn9koJq5Mg559fBAD")          # Secret Code from Shoonya Portal → Profile → API
AUTH_CODE   = os.getenv("SHOONYA_AUTH_CODE", "6cb98c3f-4863-4f20-8eb8-b0d6a309c042")            # Auth Code from OAuth redirect URL

# ==========================================
# 2. SHOOONYA API INITIALIZATION (NEW OAuth)
# ==========================================
# NOTE: Host URL changed from NorenWClientTP to NorenWClientAPI
shoonya = NorenApi(
    host='https://api.shoonya.com/NorenWClientAPI/',
    websocket='wss://api.shoonya.com/NorenWSAPI/'
)

def login_to_shoonya():
    try:
        if not AUTH_CODE:
            logging.error("❌ SHOONYA_AUTH_CODE is missing. Get it from OAuth redirect URL.")
            logging.error("   Open: https://api.shoonya.com/OAuthlogin/authorize/oauth?client_id=FA47800_U")
            logging.error("   Login, then copy the 'code' from the redirect URL.")
            return

        # Step 1: Compute checksum = SHA256(CLIENT_ID + SECRET_CODE + AUTH_CODE)
        checksum = hashlib.sha256(
            (CLIENT_ID + SECRET_CODE + AUTH_CODE).encode()
        ).hexdigest()
        logging.info(f"Checksum computed: {checksum[:20]}...")

        # Step 2: Exchange auth_code for access token
        logging.info("Exchanging auth code for access token...")
        session = shoonya.gen_access_token(
            uid=USER_ID,
            code=AUTH_CODE,
            appkey=checksum
        )
        logging.info(f"Session response: {session}")

        if session and session.get('stat') == 'Ok':
            access_token = session.get('susertoken', '')
            account_id = session.get('actid', USER_ID)
            logging.info(f"Access Token obtained: {access_token[:20]}...")

            # Step 3: Inject the OAuth header for all subsequent API calls
            shoonya.injectOAuthHeader(access_token, USER_ID, account_id)
            logging.info("✅ Shoonya OAuth Login Successful! Token injected.")
        else:
            logging.error(f"❌ Shoonya Login Failed: {session}")
    except Exception as e:
        logging.error(f"Login Exception: {e}")

# Run login on startup
login_to_shoonya()

# ==========================================
# 3. DYNAMIC TOP 6 LEADERBOARD
# ==========================================
class PatternLeaderboard:
    def __init__(self):
        self.stats = {}
        self.lock = threading.Lock()

    def update_pattern(self, pattern_name: str, win_pct: float, ev_r: float):
        with self.lock:
            self.stats[pattern_name] = {'win_pct': win_pct, 'ev_r': ev_r}
            logging.info(f"📊 Leaderboard Updated: {pattern_name} | Win%: {win_pct} | EV R: {ev_r}")

    def get_top_patterns(self, top_n=6):
        with self.lock:
            if not self.stats:
                return []
            sorted_patterns = sorted(
                self.stats.items(),
                key=lambda x: (x[1]['win_pct'], x[1]['ev_r']),
                reverse=True
            )
            return [p[0] for p in sorted_patterns[:top_n]]

leaderboard = PatternLeaderboard()

# ==========================================
# 4. NATGASMINI OPTION MAPPING
# ==========================================
def get_natgasmini_option_token(spot_price, side):
    base_strike = round(spot_price / 10) * 10
    strike = base_strike - 10 if side == 'long' else base_strike + 10
    option_type = 'CE' if side == 'long' else 'PE'

    current_expiry = "12DEC26"  # Update dynamically in production
    search_symbol = f"NATGASMINI {current_expiry} {strike} {option_type}"

    search_result = shoonya.searchscrip(exchange='MCX', searchtext=search_symbol)
    if search_result and 'values' in search_result:
        return search_result['values'][0]['token']
    return None

# ==========================================
# 5. WEBHOOK RECEIVER & EXECUTION
# ==========================================
@app.post("/webhook/shoonya")
async def tradingview_webhook(request: Request):
    try:
        payload = await request.json()
        logging.info(f"📥 Received Alert: {payload}")

        event = payload.get('event')
        pattern_name = payload.get('pattern', 'Unknown')
        side = payload.get('side')
        entry_price = float(payload.get('entry', 0))

        win_pct = float(payload.get('win_pct', 0))
        ev_r = float(payload.get('ev_r', 0))

        # --- ACTION 1: UPDATE LEADERBOARD ---
        if win_pct > 0 or ev_r != 0:
            leaderboard.update_pattern(pattern_name, win_pct, ev_r)

        # --- ACTION 2: EXECUTE TRADE (Only on Entry) ---
        if event != 'entry':
            return {"status": "ignored", "reason": "Not an entry event"}

        # --- THE TOP 6 FILTER ---
        top_6 = leaderboard.get_top_patterns(top_n=6)
        logging.info(f"🏆 Current Top 6 Patterns: {top_6}")

        if pattern_name not in top_6:
            logging.warning(f"🚫 Trade REJECTED: '{pattern_name}' is not in the Top 6.")
            return {"status": "rejected", "reason": "Pattern not in Top 6"}

        # --- EXECUTE ON SHOOONYA ---
        option_token = get_natgasmini_option_token(entry_price, side)
        if not option_token:
            return {"status": "error", "reason": "Option token not found"}

        order = shoonya.place_order(
            buy_or_sell='B',
            product_type='M',
            exchange='MCX',
            tradingsymbol=option_token,
            quantity=1000,
            discloseqty=0,
            price_type='MKT',
            price=0,
            trigger_price=0,
            retention='DAY',
            remarks='Harmonic_Top6_Auto'
        )

        logging.info(f"✅ Order Placed for {pattern_name}: {order}")
        return {"status": "success", "order": order}

    except Exception as e:
        logging.error(f"❌ Webhook Error: {str(e)}")
        return {"status": "error", "message": str(e)}
