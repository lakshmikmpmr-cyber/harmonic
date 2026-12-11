from fastapi import FastAPI, Request
import hashlib
import requests
import logging
import threading
import os
import json

logging.basicConfig(level=logging.INFO)
app = FastAPI()

# ==========================================
# 1. CREDENTIALS (From Render Environment Variables)
# ==========================================
CLIENT_ID   = os.getenv("SHOONYA_CLIENT_ID", "FA47800_U")
USER_ID     = os.getenv("SHOONYA_USER_ID", "FA47800_U")
SECRET_CODE = os.getenv("SHOONYA_SECRET_CODE", "zAMqIepEzqf50fDdZRYiYfdaDEAiDdQbp09xfZfCC428qnCCn9koJq5Mg559fBAD")
AUTH_CODE   = os.getenv("SHOONYA_AUTH_CODE", "875531a6-857f-4707-b0c4-74f81a13da56")

# Global variable to store the access token
ACCESS_TOKEN = None
ACCOUNT_ID = None

# ==========================================
# 2. SHOOONYA OAuth LOGIN (Corrected Endpoint & Format)
# ==========================================
def login_to_shoonya():
    global ACCESS_TOKEN, ACCOUNT_ID
    
    try:
        if not AUTH_CODE:
            logging.error("❌ SHOONYA_AUTH_CODE is missing.")
            logging.error("   Get it from: https://api.shoonya.com/OAuthlogin/investor-entry-level/login?api_key=FA47800_U&route_to=FA47800_U")
            return

        # Step 1: Compute checksum = SHA256(CLIENT_ID + SECRET_CODE + AUTH_CODE)
        checksum = hashlib.sha256(
            (CLIENT_ID + SECRET_CODE + AUTH_CODE).encode()
        ).hexdigest()
        logging.info(f"Checksum computed: {checksum[:20]}...")

        # Step 2: Exchange auth_code for access token
        logging.info("Exchanging auth code for access token...")
        
        login_url = "https://api.shoonya.com/NorenWClientAPI/GenAcsTok"
        payload = {
            "uid": USER_ID,
            "code": AUTH_CODE,
            "appkey": checksum
        }
        
        # Shoonya API requires jData=<JSON> as form data
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        data = {"jData": json.dumps(payload)}
        
        response = requests.post(login_url, data=data, headers=headers, timeout=10)
        logging.info(f"Login response status: {response.status_code}")
        logging.info(f"Login response: {response.text[:300]}")
        
        if response.status_code == 200:
            session = response.json()
            if session.get('stat') == 'Ok':
                ACCESS_TOKEN = session.get('susertoken', '')
                ACCOUNT_ID = session.get('actid', USER_ID)
                logging.info(f"✅ Access Token obtained: {ACCESS_TOKEN[:20]}...")
                logging.info(f"✅ Account ID: {ACCOUNT_ID}")
            else:
                logging.error(f"❌ Login failed: {session}")
        else:
            logging.error(f"❌ Login HTTP error: {response.status_code}")
            
    except Exception as e:
        logging.error(f"Login Exception: {e}")

# Run login on startup
login_to_shoonya()

# ==========================================
# 3. HELPER: Make Authenticated API Calls
# ==========================================
def shoonya_api_call(endpoint, payload):
    """Make an authenticated API call to Shoonya"""
    global ACCESS_TOKEN
    
    if not ACCESS_TOKEN:
        logging.error("❌ No access token available. Login failed.")
        return None
    
    url = f"https://api.shoonya.com/NorenWClientAPI/{endpoint}"
    headers = {
        "Authorization": f"Bearer {ACCESS_TOKEN}",
        "Content-Type": "application/x-www-form-urlencoded"
    }
    data = {"jData": json.dumps(payload)}
    
    try:
        response = requests.post(url, data=data, headers=headers, timeout=10)
        if response.status_code == 200:
            return response.json()
        else:
            logging.error(f"API call failed: {response.status_code} - {response.text}")
            return None
    except Exception as e:
        logging.error(f"API call exception: {e}")
        return None

# ==========================================
# 4. DYNAMIC TOP 6 LEADERBOARD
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
# 5. NATGASMINI OPTION MAPPING
# ==========================================
def get_natgasmini_option_token(spot_price, side):
    base_strike = round(spot_price / 10) * 10
    strike = base_strike - 10 if side == 'long' else base_strike + 10
    option_type = 'CE' if side == 'long' else 'PE'

    current_expiry = "12DEC26"  # Update dynamically in production
    search_symbol = f"NATGASMINI {current_expiry} {strike} {option_type}"

    payload = {
        "uid": USER_ID,
        "stext": search_symbol
    }
    result = shoonya_api_call("SearchScrip", payload)
    
    if result and result.get('stat') == 'Ok' and 'values' in result:
        return result['values'][0]['token']
    return None

# ==========================================
# 6. WEBHOOK RECEIVER & EXECUTION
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

        # Place order using authenticated API call
        order_payload = {
            "uid": USER_ID,
            "actid": ACCOUNT_ID,
            "exch": "MCX",
            "tsym": option_token,
            "qty": "1000",
            "prc": "0",
            "trgprc": "0",
            "dscqty": "0",
            "prd": "M",
            "trantype": "B",
            "prctyp": "MKT",
            "ret": "DAY",
            "remarks": "Harmonic_Top6_Auto"
        }
        
        order = shoonya_api_call("PlaceOrder", order_payload)
        
        if order and order.get('stat') == 'Ok':
            logging.info(f"✅ Order Placed for {pattern_name}: {order}")
            return {"status": "success", "order": order}
        else:
            logging.error(f"❌ Order failed: {order}")
            return {"status": "error", "order": order}

    except Exception as e:
        logging.error(f"❌ Webhook Error: {str(e)}")
        return {"status": "error", "message": str(e)}

# ==========================================
# 7. HEALTH CHECK ENDPOINT
# ==========================================
@app.get("/")
def health_check():
    return {
        "status": "running",
        "token_status": "active" if ACCESS_TOKEN else "missing",
        "top_patterns": leaderboard.get_top_patterns(6)
    }
