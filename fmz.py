# -*- coding: utf-8 -*-  

import warnings
warnings.filterwarnings("ignore", category=DeprecationWarning)

import sys
import os
import platform
import base64
import time
import datetime
import json
import tempfile
import zlib
import math
import ctypes 
import traceback
import socket
import signal
import copy
import inspect
import io
import struct
import threading
import uuid
try:
    import md5
    import urllib2
except:
    import hashlib as md5
    import urllib.request as urllib2

try:
    import ssl
    ssl._create_default_https_context = ssl._create_unverified_context
except:
    pass

try:
    from urllib import urlencode
except:
    from urllib.parse import urlencode

DATASERVER = os.getenv("DATASERVER", "http://q.fmz.com")

isPython3 = sys.version_info[0] >= 3
gg = globals()
gg['NaN'] = None
gg['null'] = None
gg['true'] = True
gg['false'] = False

# https://hynek.me/articles/hasattr/
saved_hasattr = hasattr    
def hasattr(obj, method):
    try:
        return saved_hasattr(obj, method)
    except:
        return False

if isPython3:
    gg['xrange'] = range
    string_types = str
else:
    string_types = basestring

def json_loads(s):
    if isPython3:
        return json.loads(s.decode('utf-8'))
    return json.loads(s)

def b2s(s):
    if isPython3:
        return s.decode('utf-8')
    return s

def safe_str(s):
    if isPython3:
        return s.encode('utf-8')
    return str(s)


BT_Status = 1 << 0
BT_Symbols = 1 << 1
BT_Indicators = 1 << 2
BT_Chart = 1 << 3
BT_ProfitLogs = 1 << 4
BT_RuntimeLogs = 1 << 5
BT_CloseProfitLogs = 1 << 6
BT_Accounts = 1 << 7
BT_Accounts_PnL = 1 << 8

def writeAtomic(path, data):
    # 并发的回测进程可能同时取同一份数据：先写临时文件再改名，别人看到的文件总是完整的
    tmp = '%s.%d.tmp' % (path, os.getpid())
    with open(tmp, 'wb') as f:
        f.write(data)
    getattr(os, 'replace', os.rename)(tmp, path)


def taskUUID():
    # 回测宿主（集群容器、托管者）设的任务标记；旧版托管者设的是 BOTVS_TASK_UUID，全部升级后去掉
    return os.getenv("TASK_UUID") or os.getenv("BOTVS_TASK_UUID")

# 下载缓存跨进程共用、按内容去重，但不能无限长：每个进程第一次用缓存目录时清一遍
# 被杀时留下的临时文件、过期与超量的缓存（只动 http_ / plugin_ 开头的缓存和 .tmp，命中时会刷新修改时间）
CACHE_TTL = 3 * 86400
CACHE_MAX = 8 << 30
_wallTime = time.time
_swept = [False]

def sweepCache(d):
    if _swept[0]:
        return
    _swept[0] = True
    try:
        now = _wallTime()
        files = []
        for n in os.listdir(d):
            p = os.path.join(d, n)
            try:
                st = os.stat(p)
                if n.endswith('.tmp'):
                    if now - st.st_mtime > 3600:
                        os.remove(p)
                elif n.startswith('http_') or n.startswith('plugin_'):
                    if now - st.st_mtime > CACHE_TTL:
                        os.remove(p)
                    else:
                        files.append((st.st_mtime, st.st_size, p))
            except OSError:
                pass
        total = sum(f[1] for f in files)
        if total > CACHE_MAX:
            files.sort()
            for _, size, p in files:
                if total <= CACHE_MAX:
                    break
                try:
                    os.remove(p)
                except OSError:
                    pass
                total -= size
    except Exception:
        pass

def readCache(path):
    """命中返回内容并刷新修改时间（别的进程清理时按最近使用保留）；没有或刚被清掉返回 None"""
    try:
        with open(path, 'rb') as f:
            data = f.read()
    except (IOError, OSError):
        return None
    try:
        os.utime(path, None)
    except OSError:
        pass
    return data

def getCacheDir():
    tmpCache = tempfile.gettempdir()+ '/cache'
    if not os.path.exists(tmpCache):
        try:
            os.mkdir(tmpCache)
        except:
            pass
    sweepCache(tmpCache)
    return tmpCache

def httpErrorBody(e):
    # HTTPError 的正文只能读一次：读过就记在异常上
    if not hasattr(e, '_body'):
        e._body = e.read()
        if e.info().get('Content-Encoding') == 'gzip':
            try:
                e._body = zlib.decompress(e._body, 16+zlib.MAX_WBITS)
            except:
                pass
    return e._body

# 取数的单次读写超时（秒）
HTTP_TIMEOUT = 300

def httpGet(url, body=None):
    try:
        req = urllib2.Request(url, data=body.encode('utf-8') if body is not None else None)
        req.add_header('Accept-Encoding', 'gzip, deflate')
        if body is not None:
            req.add_header('Content-Type', 'application/json')
        # 连接半开（对端不再发数据也不断开）时别永远等下去：超时按网络错误交给引擎，与 Node 的 300 秒一致
        resp = urllib2.urlopen(req, timeout=HTTP_TIMEOUT)
        data = resp.read()
        if resp.info().get('Content-Encoding') == 'gzip':
            data = zlib.decompress(data, 16+zlib.MAX_WBITS)
        return data
    except urllib2.HTTPError as e:
        headers = dict(e.info())
        error_body = httpErrorBody(e)
        print("urllib2.HTTPError - Code: %s, URL: %s, Headers: %s, Body: %s" % (e.code, e.url, headers, error_body))
        raise

class Std:
    @staticmethod
    def _skip(arr, period):
        k = 0
        j = 0
        for j in xrange(0, len(arr)):
            if arr[j] is not None:
                k+=1
            if k == period:
                break
        return j

    @staticmethod
    def _sum(arr, num):
        s = 0.0
        for i in xrange(0, num):
            if arr[i] is not None:
                s += arr[i]
        return s

    @staticmethod
    def _avg(arr, num):
        if len(arr) == 0:
            return 0
        s = 0.0
        n = 0
        for i in xrange(0, min(len(arr), num)):
            if arr[i] is not None:
                s += arr[i]
                n += 1
        if n == 0:
            return 0
        return s / n

    @staticmethod
    def _zeros(n):
        return [0.0] * n 

    @staticmethod
    def _set(arr, start, end, value):
        for i in xrange(start, min(len(arr), end)):
            arr[i] = value

    @staticmethod
    def _diff(a, b):
        d = [None] * len(b)
        for i in xrange(0, len(b)):
            if a[i] is not None and b[i] is not None:
                d[i] = a[i] - b[i]
        return d

    @staticmethod
    def _move_diff(a):
        d = [None] * (len(a)-1)
        for i in xrange(1, len(a)):
            d[i-1] = a[i] - a[i-1]
        return d

    @staticmethod
    def _cmp(arr, start, end, cmpFunc):
        v = arr[start]
        for i in xrange(start, end):
            v = cmpFunc(arr[i], v)
        return v

    @staticmethod
    def _filt(records, n, attr, iv, cmpFunc):
        if len(records) < 2:
            return None
        v = iv
        pos = 0
        if n != 0:
            pos = len(records) - min(len(records)-1, n) - 1
        for i in xrange(len(records)-2, pos-1, -1):
            if records[i] is not None:
                if attr is not None:
                    v = cmpFunc(v, records[i][attr])
                else:
                    v = cmpFunc(v, records[i])
        return v

    @staticmethod
    def _ticks(records):
        if len(records) == 0:
            return []
        if isinstance(records[0], int) or isinstance(records[0], float):
            return records

        ticks = [None] * len(records)
        for i in xrange(0, len(records)):
            ticks[i] = records[i]['Close']
        return ticks

    @staticmethod
    def _sma(S, period):
        R = Std._zeros(len(S))
        j = Std._skip(S, period)
        Std._set(R, 0, j, None)
        if j < len(S):
            s = 0
            for i in xrange(j, len(S)):
                if i == j:
                    s = Std._sum(S, i+1)
                else:
                    s += S[i] - S[i-period]
                R[i] = s / period
        return R

    @staticmethod
    def _smma(S, period):
        R = Std._zeros(len(S))
        j = Std._skip(S, period)
        Std._set(R, 0, j, None)
        if j < len(S):
            R[j] = Std._avg(S, j+1)
            for i in xrange(j+1, len(S)):
                R[i] = (R[i-1] * (period-1) + S[i]) / period
        return R

    @staticmethod
    def _ema(S, period):
        R = Std._zeros(len(S))
        multiplier = 2.0 / (period + 1)
        j = Std._skip(S, period)
        Std._set(R, 0, j, None)
        if j < len(S):
            R[j] = Std._avg(S, j+1)
            for i in xrange(j+1, len(S)):
                R[i] = ((S[i] - R[i-1] ) * multiplier) + R[i-1]
        return R

class TAInstance:
    def __init__(self, logPtr = None):
        self._logPtr = logPtr

    def _log(self, name, *args):
        if self._logPtr is not None:
            self._logPtr(name, safe_str(','.join(map(str, args))))

    @staticmethod
    def Highest(records, n, attr=None):
        return Std._filt(records, n, attr, 5e-324, max)

    @staticmethod
    def Lowest(records, n, attr=None):
        return Std._filt(records, n, attr, 1.7976931348623157e+308, min)

    def MA(self, records, period=9):
        self._log('MA', period)

        return Std._sma(Std._ticks(records), period)

    def SMA(self, records, period=9):
        self._log('SMA', period)

        return Std._sma(Std._ticks(records), period)

    def EMA(self, records, period=9):
        self._log('EMA', period)

        return Std._ema(Std._ticks(records), period)

    def MACD(self, records, fastEMA=12, slowEMA=26, signalEMA=9):
        self._log('MACD', fastEMA, slowEMA, signalEMA)

        ticks = Std._ticks(records)
        slow = Std._ema(ticks, slowEMA)
        fast = Std._ema(ticks, fastEMA)
        # DIF
        dif = Std._diff(fast, slow)
        # DEA
        sig = Std._ema(dif, signalEMA)
        histogram = Std._diff(dif, sig)
        return [ dif, sig, histogram]

    def BOLL(self, records, period=20, multiplier=2):
        self._log('BOLL', period, multiplier)

        S = Std._ticks(records)
        j = period - 1
        while j < len(S) and (S[j] is None):
            j+=1
        UP = Std._zeros(len(S))
        MB = Std._zeros(len(S))
        DN = Std._zeros(len(S))
        Std._set(UP, 0, j, None)
        Std._set(MB, 0, j, None)
        Std._set(DN, 0, j, None)
        n = 0.0
        for i in xrange(j, len(S)):
            if i == j:
                for k in xrange(0, period):
                    n += S[k]
            else:
                n = n + S[i] - S[i - period]
            ma = n / period
            d = 0
            for k in xrange(i+1-period, i+1):
                d += (S[k] - ma) * (S[k] - ma)
            stdev = math.sqrt(d / period)
            up = ma + (multiplier * stdev)
            dn = ma - (multiplier * stdev)
            UP[i] = up
            MB[i] = ma
            DN[i] = dn
        return [UP, MB, DN]

    def KDJ(self, records, n=9, k=3, d=3):
        self._log('KDJ', n, k, d)

        RSV = Std._zeros(len(records))
        Std._set(RSV, 0, n - 1, None)
        K = Std._zeros(len(records))
        D = Std._zeros(len(records))
        J = Std._zeros(len(records))

        hs = Std._zeros(len(records))
        ls = Std._zeros(len(records))
        for i in xrange(0, len(records)):
            hs[i] = records[i]['High']
            ls[i] = records[i]['Low']

        for i in xrange(0, len(records)):
            if i >= (n - 1):
                c = records[i]['Close']
                h = Std._cmp(hs, i - (n - 1), i + 1, max)
                l = Std._cmp(ls, i - (n - 1), i + 1, min)
                RSV[i] = (100 * ((c - l) / (h - l))) if h != l else 100
                K[i] = float(1 * RSV[i] + (k - 1) * K[i - 1]) / k
                D[i] = float(1 * K[i] + (d - 1) * D[i - 1]) / d
            else:
                K[i] = D[i] = 50.0
                RSV[i] = 0.0
            J[i] = 3 * K[i] - 2 * D[i]
        # remove prefix
        for i in xrange(0, n-1):
            K[i] = D[i] = J[i] = None
        return [K, D, J]

    def RSI(self, records, period=14):
        self._log('RSI', period)

        n = period
        rsi = Std._zeros(len(records))
        Std._set(rsi, 0, len(rsi), None)
        if len(records) < n:
            return rsi

        ticks = Std._ticks(records)
        deltas = Std._move_diff(ticks)
        seed = deltas[:n]
        up = 0.0
        down = 0.0
        for i in xrange(0, len(seed)):
            if seed[i] >= 0:
                up += seed[i]
            else:
                down += seed[i]
        up /= n
        down /= n
        down = -down
        if down != 0:
            rs = up / down
        else:
            rs = 0
        rsi[n] = 100 - 100 / (1 + rs)
        delta = 0.0
        upval = 0.0
        downval = 0.0
        for i in xrange(n+1, len(ticks)):
            delta = deltas[i - 1]
            if delta > 0:
                upval = delta
                downval = 0.0
            else:
                upval = 0.0
                downval = -delta
            up = (up * (n - 1) + upval) / n
            down = (down * (n - 1) + downval) / n
            rs = 0 if down == 0 else (up / down)
            rsi[i] = 100 - 100 / (1 + rs)
        return rsi

    def OBV(self, records):
        self._log('OBV')

        if len(records) == 0:
            return []

        if 'Close' not in records[0]:
            raise "self.OBV argument must KLine"

        R = Std._zeros(len(records))
        for i in xrange(0, len(records)):
            if i == 0:
                R[i] = records[i]['Volume']
            elif records[i]['Close'] >= records[i - 1]['Close']:
                R[i] = R[i - 1] + records[i]['Volume']
            else:
                R[i] = R[i - 1] - records[i]['Volume']
        return R

    def ATR(self, records, period=14):
        self._log('ATR', period)

        if len(records) == 0:
            return []
        if 'Close' not in records[0]:
            raise "self.ATR argument must KLine"

        R = Std._zeros(len(records))
        m = 0.0
        n = 0.0
        for i in xrange(0, len(records)):
            TR = 0
            if i == 0:
                TR = records[i]['High'] - records[i]['Low']
            else:
                TR = max(records[i]['High'] - records[i]['Low'], abs(records[i]['High'] - records[i - 1]['Close']), abs(records[i - 1]['Close'] - records[i]['Low']))
            m += TR
            if i < period:
                n = m / (i + 1)
            else:
                n = (((period - 1) * n) + TR) / period
            R[i] = n
        return R

    def Alligator(self, records, jawLength=13, teethLength=8, lipsLength=5):
        self._log('Alligator', jawLength, teethLength, lipsLength)
        
        ticks = []
        for i in xrange(0, len(records)):
            ticks.append((records[i]['High'] + records[i]['Low']) / 2)
        return [
            [None]*8+Std._smma(ticks, jawLength), # // jaw (blue)
            [None]*5+Std._smma(ticks, teethLength), # teeth (red)
            [None]*3+Std._smma(ticks, lipsLength) # lips (green)
        ]

    def CMF(self, records, period=20):
        self._log('CMF', period)

        ret = []
        sumD = 0.0
        sumV = 0.0
        arrD = []
        arrV = []
        for i in xrange(0, len(records)):
            d = 0.0
            if records[i]['High'] != records[i]['Low']:
                d = (2 * records[i]['Close'] - records[i]['Low'] - records[i]['High']) / (records[i]['High'] - records[i]['Low']) * records[i]['Volume']
            arrD.append(d)
            arrV.append(records[i]['Volume'])
            sumD += d
            sumV += records[i]['Volume']
            if i >= period:
                sumD -= arrD.pop(0)
                sumV -= arrV.pop(0)
            ret.append(sumD / sumV)
        return ret
# end of TA

class DummyModule:
    def __init__(self, name):
        self.__name = name
        sys.modules['talib'] = self
    def __getattr__(self, attr):
        if attr == '__file__':
            return 'talib.py'
        raise Exception('Please install %s module for python (%s)' % (self.__name, attr))

class MyList(list):
    def __init__(self, data):
        super(MyList, self).__init__(data)
        self.__data = data
    def __getattr__(self, attr):
        if attr.startswith('_'):
            raise AttributeError
        ret = []
        for item in self.__data:
            ret.append(item[attr])
        if HasTALib:
            ret = numpy.array(ret, dtype='float64')
        setattr(self, attr, ret)
        return ret

HasTALib = False
try:
    import talib
    import numpy
    HasTALib = True
except ImportError:
    talib = DummyModule('talib')


# “>>> browser” 到 “<<< browser” 之间的几段，浏览器里的 Python 回测用的是同一份（tools/build.py 的 browser_py 取出）
# >>> browser
class dic2obj(dict):
    def __getattr__(self, name):
        if name in self:
            return self[name]
        else:
            raise AttributeError("no attribute '%s'" % name)

    def __setattr__(self, name, value):
        self[name] = value

    def __delattr__(self, name):
        if name in self:
            del self[name]
        else:
            raise AttributeError("no attribute '%s'" % name)

# <<< browser
def _status_arg(item):
    """LogStatus 参数整形，对齐 JS：字典 / 列表 → JSON 文本（NaN / ±inf 写 null），前端据此渲染
    状态栏组件；单独传的 NaN / ±inf 写成文字 nan / inf；其余原样。表格由调用方先包好反引号。"""
    if isinstance(item, float) and (math.isnan(item) or math.isinf(item)):
        return str(item)
    if isinstance(item, (dict, list, tuple)):
        try:
            # NaN / ±inf：先按 JSON 记号写出，读回时换成 None（null），与 JS JSON.stringify 一致。
            # 不用递归辅助函数：打包混淆器不改推导式里的函数名，递归调用会变成未定义的名字。
            plain = json.loads(json.dumps(item, default=str), parse_constant=lambda c: None)
            return json.dumps(plain, separators=(',', ':'), ensure_ascii=not isPython3)
        except Exception:
            return str(item)
    return item


def JoinArgs(args, status=False):
    arr = []
    for item in args:
        if hasattr(item, 'savefig') and callable(item.savefig):
            d = io.BytesIO()
            item.savefig(d, format="png")
            arr.append('`data:image/png;base64,%s`'%(base64.b64encode(d.getvalue()).decode('utf-8')))
        elif isinstance(item, dict) and item.get('type') == 'table' and item.get('cols'):
            arr.append('`%s`' % json.dumps(item))
        elif status and isinstance(item, (dict, list, tuple, float)):
            # 只有 LogStatus：字典 / 列表转 JSON（与 JS 一致），Log 等其它日志保持原样
            arr.append(str(_status_arg(item)))
        else:
            arr.append(str(item))
    return safe_str(' '.join(arr))

def _t(v):
    """bytes -> str (JoinArgs and friends return bytes on Python 3)"""
    if isinstance(v, bytes):
        return v.decode('utf-8', 'replace')
    return v

_enc = json.JSONEncoder(separators=(',', ':'), allow_nan=False).encode
_scan = json.decoder.JSONDecoder(object_hook=dic2obj).scan_once

class StopError(EOFError, RuntimeError):
    """回测结束或已终止（只支持实盘的接口被调用）：之后每个接口都再抛一次，接住了也走不下去"""


class _Api(object):
    """The one entry into the engine (api_call, the same call table as JS): name + JSON args -> value.
    The engine only reports how a call ended; the exceptions are raised here: the end of the
    backtest is EOFError, an engine error is Exception(message). NaN/inf arguments are refused
    (ValueError) rather than silently turned into something else."""
    def __init__(self, lib, ctx):
        lib.api_call.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t]
        lib.api_call.restype = ctypes.c_char_p
        self.call = lib.api_call
        self.ctx = ctx

    def __call__(self, name, *args):
        a = _enc(args).encode('utf-8')
        r = self.call(self.ctx, name, a, len(a)).decode('utf-8')
        c = r[0]
        if c == 'r':
            return _scan(r, 1)[0]
        if c == 'x':
            raise StopError()
        raise Exception(_scan(r, 1)[0])

def _ticker(t):
    if t is not None and 'Info' not in t:
        t['Info'] = None
    return t

def _keyed(v, keys):
    """Rebuild dicts in the field order Python strategies have always printed"""
    if v is None:
        return None
    return [dic2obj([(k, d[k]) for k in keys if k in d]) for d in v]

_TICKER_PX = ('High', 'Low', 'Open', 'Sell', 'Buy', 'Last')
_PRICE_PX = ('Price',)
_BAR_PX = ('Open', 'High', 'Low', 'Close')
_ACCOUNT_PX = ('Balance', 'FrozenBalance')
_ORDER_PX = ('Price', 'AvgPrice', 'Fee')
_POSITION_PX = ('Price', 'Profit')

_POSITION_KEYS = ('MarginLevel', 'Amount', 'FrozenAmount', 'Price', 'Profit', 'Margin', 'Type', 'Symbol', 'ContractType')

def _positions(v):
    v = _keyed(v, _POSITION_KEYS)
    if v is not None:
        for p in v:
            if not p.get('ContractType'):
                p.pop('ContractType', None)
    return v

def _order_id(r):
    return int(r) if r is not None and r > 0 else None

# >>> browser
def _ctx_objify(v):
    """引擎 JSON → 带属性访问的 dict（`b.bids` 与 `b["bids"]` 都能用）"""
    if isinstance(v, dict) and not isinstance(v, dic2obj):
        return dic2obj((k, _ctx_objify(x)) for k, x in v.items())
    if isinstance(v, list):
        return [_ctx_objify(x) for x in v]
    return v


class Subscription(object):
    """ctx.subscribe 的返回值：订阅身份（只读）加 book / positions / balances / unsubscribe，与实盘相同"""

    __slots__ = ("id", "ex", "channel", "symbol", "depth", "interval", "group", "_ctx", "_active")

    def __init__(self, ctx, info):
        for k in ("id", "ex", "channel", "symbol", "depth", "interval", "group"):
            object.__setattr__(self, k, info.get(k))
        object.__setattr__(self, "_ctx", ctx)
        object.__setattr__(self, "_active", True)

    def __setattr__(self, name, value):
        raise AttributeError("Subscription attributes are read-only")

    def __repr__(self):
        return "Subscription(%s)" % json.dumps(self.info(), sort_keys=True)

    def info(self):
        return {"id": self.id, "ex": self.ex, "channel": self.channel, "symbol": self.symbol,
                "depth": self.depth, "interval": self.interval, "group": self.group}

    def _alive(self, what, channel):
        if self.channel != channel:
            raise Exception("%s: subscription %s is a %s subscription, not %s" % (what, self.id, self.channel, channel))
        if not self._active:
            raise Exception("%s: subscription %s was unsubscribed" % (what, self.id))

    def book(self, n=None):
        self._alive("book", "depth")
        return self._ctx._book(self.id, self.depth or 5 if n is None else n)

    def positions(self):
        self._alive("positions", "private")
        return _ctx_objify(self._ctx._value("positions", {"stream": self.id}))

    def balances(self):
        self._alive("balances", "private")
        return _ctx_objify(self._ctx._value("balances", {"stream": self.id}))

    def unsubscribe(self):
        if not self._active:
            return
        self._ctx._text("unsubscribe", {"stream": self.id})
        object.__setattr__(self, "_active", False)


class SubscriptionList(list):
    def unsubscribe(self):
        for s in self:
            s.unsubscribe()


class CtxRecord(dic2obj):
    pass


# 事件的 book() 读簿要经 ctx（dic2obj 的属性都映射到键上，不能把 ctx 存在事件里）
_CTX_OF_EVENT = [None]


class CtxEvent(dic2obj):
    def book(self, n=None):
        if self.get("kind") != "depth":
            raise Exception("book: event of kind %s is not a depth event" % self.get("kind"))
        return _CTX_OF_EVENT[0]._book(self["stream"], self.get("depth") or 5 if n is None else n)


def _ctx_stream_ids(v, out):
    if isinstance(v, (list, tuple)):
        for x in v:
            _ctx_stream_ids(x, out)
    elif isinstance(v, Subscription):
        out.append(v.id)
    elif isinstance(v, int) and not isinstance(v, bool):
        out.append(v)
    else:
        raise TypeError("ctx.poll: streams must be Subscriptions, stream ids or (nested) lists of them, got %r" % (v,))
    return out


class CtxError(Exception):
    """ctx.order / ctx.cancel / ctx.submit 的失败返回值（不抛，用 isinstance 判），与实盘相同"""


class CtxApp(object):
    """ctx.app：前端通道。回测里没有页面，怎么处理由引擎定（三种语言同一处）：往页面推的丢弃、
    查询类的按没人在看回答，回测照常跑；带超时等页面消息的（poll(timeout_ms > 0)）终止回测"""

    def __init__(self, api):
        self._api = api

    def _call(self, m, *a):
        r = self._api(b'Ctx_Call', 'app', json.dumps({"m": m, "a": list(a)}))
        if 'e' in r:
            raise Exception(r['e'])
        return json.loads(r['r'])

    def poll(self, timeout_ms=0):
        return self._call('poll', timeout_ms or 0)

    def reply(self, *args, **kwargs):
        return self._call('reply')

    fail = reply

    def publish(self, *args, **kwargs):
        return self._call('publish')

    def send(self, *args, **kwargs):
        return self._call('send')

    def subscribers(self, *args, **kwargs):
        return self._call('subscribers')

    @property
    def connected(self):
        return self._call('connected')


class Ctx(object):
    """策略里的全局 ctx（实现在引擎里，三种语言共用；这里只是 Python 的外形，与实盘相同）"""

    STREAM_TIMER = 1
    STREAM_STATUS = 2
    STREAM_ORDER_ACK = 4

    def __init__(self, api):
        self._api = api
        _CTX_OF_EVENT[0] = self
        self.app = CtxApp(api)

    def _reply(self, method, args):
        return self._api(b'Ctx_Call', method, args if isinstance(args, str) else json.dumps(args))

    def _text(self, method, args=''):
        r = self._reply(method, args)
        if 'e' in r:
            raise Exception(r['e'])
        return r['r']

    def _value(self, method, args=''):
        t = self._text(method, args)
        return None if t == '' else json.loads(t)

    def _trade(self, method, args, shape=None):
        r = self._reply(method, args)
        if 'e' in r:
            return CtxError(r['e'])
        return shape(r['r']) if shape else r['r']

    def _book(self, stream, n):
        return _ctx_objify(self._value("book", {"stream": stream, "n": n}))

    @staticmethod
    def _exchange(ex):
        """第一参 → (账户下标, 交易所对象此刻的统一符号 或 None)"""
        get_index = getattr(ex, "GetIndex", None)
        if callable(get_index):
            pair = str(ex.GetCurrency() or "")
            ct = str(ex.GetContractType() or "")
            return get_index(), pair + "." + ct if pair and ct and "." not in pair else pair
        if isinstance(ex, bool):
            raise TypeError("exchange must be an account index or an exchange object")
        if isinstance(ex, int):
            return ex, None
        if isinstance(ex, str) and ex.strip().isdigit():
            return int(ex), None
        raise TypeError("exchange must be an account index or an exchange object (with GetIndex())")

    def subscribe(self, *args, **kwargs):
        if kwargs or len(args) != 2:
            raise TypeError("ctx.subscribe(exchange, opts) takes exactly two arguments; symbol goes "
                            "inside opts: {channel, symbol, depth, interval, mode, buffer}")
        ex, opts = args
        if not isinstance(opts, dict):
            raise TypeError("ctx.subscribe: opts must be a dict {channel, symbol, depth, interval, mode, buffer}")
        index, current = self._exchange(ex)
        channel = opts.get("channel") or "ticker"
        o = dict(opts)
        if current is not None and channel not in ("private", "tickers") and opts.get("symbol") in (None, ""):
            o["symbol"] = current
        if isinstance(o.get("symbol"), tuple):
            o["symbol"] = list(o["symbol"])
        o["exchange"] = index
        info = self._value("subscribe", o)
        if isinstance(info, list):
            return SubscriptionList(Subscription(self, i) for i in info)
        return Subscription(self, info)

    def poll(self, streams=None, timeout_ms=None):
        if isinstance(streams, dict):
            raise TypeError("ctx.poll: the options form {streams, sources} is JavaScript-only; "
                            "call ctx.poll(streams, timeout_ms)")
        ids = [] if streams is None else _ctx_stream_ids(streams, [])
        if timeout_ms is not None and (isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int) or timeout_ms < 0):
            raise TypeError("ctx.poll: timeout_ms must be a non-negative integer or None")
        ev = self._api(b'Ctx_Poll', ids, timeout_ms)
        if ev is None:
            return None
        ev["nano"] = int(ev["nano"])  # 事件 JSON 里是字符串（JS 放不下），Python 用 int
        return CtxEvent(ev)

    def connectors(self):
        return _ctx_objify(self._value("connectors"))

    def order(self, ex, symbol, side, px, qty, opts=None):
        if opts is not None and not isinstance(opts, dict):
            return CtxError("ctx.order: opts must be a dict or None")
        index, _ = self._exchange(ex)
        return self._trade("order", {"exchange": index, "symbol": symbol, "side": side, "px": px, "qty": qty, "opts": opts})

    def cancel(self, ex, symbol, id):
        index, _ = self._exchange(ex)
        return self._trade("cancel", {"exchange": index, "symbol": symbol, "id": str(id)}, lambda _: None)

    def submit(self, ex, req):
        if not isinstance(req, dict):
            return CtxError("ctx.submit: req must be a dict")
        index, _ = self._exchange(ex)
        return self._trade("submit", {"exchange": index, "req": req}, json.loads)


class AsyncRet:
    routineId = 0
    def __init__(self, v):
        self.isWait = False
        self.v = v
        AsyncRet.routineId += 1

    def wait(self, timeout=0):
        if self.isWait:
            return (None, False)
        self.isWait = True
        return (self.v, True)

    def __repr__(self):
        return '<Go %d>' % AsyncRet.routineId

# <<< browser
class Exchange:
    def __init__(self, api, idx, opt, cfg):
        self.api = api
        self.idx = idx
        self._markets = None
        self._markets_version = None
        self.kv = {}
        self.opt = opt
        self.cfg = cfg
        self.name = cfg["Id"]
        self.label = cfg["Label"]
        self.currency = '%s_%s' % (cfg["BaseCurrency"], cfg["QuoteCurrency"])
        self.baseCurrency = cfg["BaseCurrency"]
        self.quoteCurrency = cfg["QuoteCurrency"]
        self.maxBarLen = cfg.get('MaxBarLen', 1000)
        self.period = opt['Period']
        self.ct = ''
        self.records_cache = {}
        self.rate = 1

    def _rated(self, row, keys):
        """SetRate 只在胶水换算，与实盘 glue（sdk/legacy/python/fmz.py）同规则：读到的计价币字段乘它"""
        if row is not None and self.rate != 1:
            for k in keys:
                if k in row:
                    row[k] *= self.rate
        return row

    def _rated_all(self, rows, keys):
        if rows is not None and self.rate != 1:
            for row in rows:
                self._rated(row, keys)
        return rows

    def _real_price(self, price):
        """下单价除回原币价；-1 市价原样。改单、条件单的价格不换算（同实盘）"""
        if self.rate != 1 and isinstance(price, (int, float)) and price > 0:
            return price / self.rate
        return price

    def Go(self, method, *args):
        return AsyncRet(getattr(self, method)(*args))

    def GetIndex(self):
        return self.idx

    def SetLabel(self, s):
        v = "" if s is None else str(s)
        if v:
            self.label = v

    def GetRawJSON(self):
        return ""

    def GetMeta(self, key):
        r = self.api(b'Ctx_Call', 'exchangeMeta', json.dumps({"ex": self.idx, "key": key}))
        return r.get('r', '')

    def Encode(self, algo, inputFormat, outputFormat, data, keyFormat='', key=''):
        r = self.api(b'Ctx_Call', 'encodeEx', json.dumps({"ex": self.idx, "algo": algo, "inFmt": inputFormat, "outFmt": outputFormat, "data": data, "keyFmt": keyFormat, "key": key}))
        if 'e' in r:
            raise Exception(r['e'])
        return r['r']

    def HMAC(self, algo, outputFormat, data, key=''):
        return self.Encode(algo, 'raw', outputFormat, data, 'raw', key)

    def G(self, *args):
        """本交易所对象私有的进程内 KV：G() 回索引、G(None) 清空、G(k) 读、G(k, None) 删、G(k, v) 写"""
        if not args:
            return self.idx
        k = args[0]
        if k is None:
            self.kv = {}
            return None
        k = str(k)
        if len(args) == 1:
            return self.kv.get(k)
        if args[1] is None:
            self.kv.pop(k, None)
            return None
        self.kv[k] = args[1]
        return None

    def GetName(self):
        return self.name

    def GetLabel(self):
        return self.label

    def GetCurrency(self):
        return self.currency

    def GetBaseCurrency(self):
        return self.baseCurrency

    def GetQuoteCurrency(self):
        return self.quoteCurrency

    def GetUSDCNY(self):
        return self.api(b'Exchange_GetUSDCNY', self.idx)

    def SetMaxBarLen(self, n):
        # 只收正数（Python 2 里数字与 None 比较不报错，缓存就再也不截了）
        try:
            n = int(n)
        except (TypeError, ValueError):
            return
        if n > 0:
            self.maxBarLen = n

    def SetPrecision(self, a, b):
        self.api(b'Exchange_SetPrecision', self.idx, a, b)

    def GetRate(self):
        return self.rate

    def SetProxy(self, s):
        pass

    def SetTimeout(self, ms):
        pass

    def SetBase(self, s):
        return self.api(b'Exchange_SetBase', self.idx, s)

    def GetBase(self):
        return self.api(b'Exchange_GetBase', self.idx)

    def SetCurrency(self, s):
        arr = s.split('_')
        if len(arr) == 2:
            self.currency = s
            self.quoteCurrency = arr[1]
            return self.api(b'Exchange_SetCurrency', self.idx, s)

    def SetRate(self, rate=1.0):
        old = self.rate
        value = float(rate)
        self.rate = value if value > 0 else 1
        return old

    def GetTrades(self, symbol=''):
        return _keyed(self._rated_all(self.api(b'Exchange_GetTrades', self.idx, symbol), _PRICE_PX), ('Id', 'Time', 'Price', 'Amount', 'Type'))

    def SetData(self, name, data):
        if not isinstance(data, string_types):
            data = json.dumps(data)
        return int(self.api(b'Exchange_SetData', self.idx, name, data))

    def GetData(self, name, timeout=60000, offset=0):
        r = self.api(b'Exchange_GetData', self.idx, name, int(timeout), int(offset))
        if r is None:
            return None
        return dic2obj({'Time': int(r['Time']), 'Data': json.loads(r['Data']) if r['Data'] else None})

    def GetTickers(self):
        v = self.api(b'Exchange_GetTickers', self.idx)
        if v is not None:
            for t in v:
                _ticker(self._rated(t, _TICKER_PX))
        return v

    def GetMarkets(self):
        # 引擎说表没变就不再取、不再解析；给策略的是副本，改了不影响下一次
        v = self.api(b'Exchange_MarketsVersion', self.idx)
        if v != self._markets_version:
            self._markets = json.loads(self.api(b'Exchange_GetMarkets', self.idx), object_hook=dic2obj)
            self._markets_version = v
        return dic2obj([(k, dic2obj(m)) for k, m in self._markets.items()])

    def GetTicker(self, symbol=''):
        return _ticker(self._rated(self.api(b'Exchange_GetTicker', self.idx, symbol), _TICKER_PX))

    def GetFundings(self, symbol=''):
        return self.api(b'Exchange_GetFundings', self.idx, symbol)

    def IO(self, k, v = 0, *more):
        if k == 'currency':
            return self.SetCurrency(v)
        if k in ('isMarketOpen', 'ismarketopen'):
            # 参数（时间戳、"CN"、品种）原样交给引擎；什么都没传时不补 0（0 会被当成时间戳）
            args = (v,) + more if (more or v != 0) else ()
            return dic2obj(self.api(b'Exchange_IO', self.idx, k, *args))
        # 字符串参数（"base" 的地址等）原样交给引擎
        return self.api(b'Exchange_IO', self.idx, k, v if isinstance(v, str) else int(v))

    def GetDepth(self, symbol=''):
        d = self.api(b'Exchange_GetDepth', self.idx, symbol)
        if d is None:
            return None
        orders, n = self._rated_all(d['Orders'], _PRICE_PX), d['AsksLen']
        return dic2obj({'Asks': orders[:n], 'Bids': orders[n:n + d['BidsLen']]})

    def GetRecords(self, symbol='', period=-1, limit=0):
        if isinstance(symbol, int):
            limit = period
            period = symbol
            symbol = ''
        if period == -1:
            period = int(self.period/1000)
        eles = self._rated_all(self.api(b'Exchange_GetRecords', self.idx, symbol, int(period)), _BAR_PX)
        if eles is None:
            return None
        k = '%s/%s/%s/%d' % (self.currency, symbol, self.ct, period)
        c = self.records_cache.get(k, None)
        if c is None or len(c) == 0:
            if len(eles) > self.maxBarLen:
                eles = eles[len(eles)-self.maxBarLen:]
            self.records_cache[k] = eles
        else:
            preTime = 0 if len(c) == 0 else c[-1]['Time']
            for ele in eles:
                t = ele['Time']
                if t == preTime:
                    c[-1] = ele
                elif t > preTime:
                    c.append(ele)
                    preTime = t
            # SetMaxBarLen 改小后，已缓存的也按新长度截
            if len(c) > self.maxBarLen:
                del c[:len(c) - self.maxBarLen]
        r = MyList(self.records_cache[k])
        if limit > 0:
            r = MyList(r[-limit:])
        return r

    def GetAssets(self):
        return _keyed(self.api(b'Exchange_GetAssets', self.idx), ('Currency', 'Amount', 'FrozenAmount'))

    def GetAccount(self):
        return self._rated(self.api(b'Exchange_GetAccount', self.idx), _ACCOUNT_PX)

    def Buy(self, price, amount=None, *extra):
        return _order_id(self.api(b'Exchange_Buy', self.idx, self._real_price(price), amount, _t(JoinArgs(extra))))

    def Sell(self, price, amount=None, *extra):
        return _order_id(self.api(b'Exchange_Sell', self.idx, self._real_price(price), amount, _t(JoinArgs(extra))))

    def CreateOrder(self, symbol, side, price, amount=None, *extra):
        return _order_id(self.api(b'Exchange_CreateOrder', self.idx, symbol, side, self._real_price(price), amount, _t(JoinArgs(extra))))

    def ModifyOrder(self, orderId, side, price, amount=None, *extra):
        return _order_id(self.api(b'Exchange_ModifyOrder', self.idx, orderId, side, price, amount, _t(JoinArgs(extra))))

    def GetOrders(self, symbol=''):
        return self._rated_all(self.api(b'Exchange_GetOrders', self.idx, symbol, False), _ORDER_PX)

    def GetHistoryOrders(self, symbol='', since=0, limit = 0):
        if isinstance(symbol, int):
            limit = since
            since = symbol
            symbol = ''
        return self._rated_all(self.api(b'Exchange_GetHistoryOrders', self.idx, symbol, False, since, limit), _ORDER_PX)

    def GetOrder(self, orderId):
        return self._rated(self.api(b'Exchange_GetOrder', self.idx, orderId, False), _ORDER_PX)

    def CancelOrder(self, orderId, *extra):
        return self.api(b'Exchange_CancelOrder', self.idx, orderId, False, _t(JoinArgs(extra))) is True

    # condition orders
    def CreateConditionOrder(self, symbol, side, amount, condition, *extra):
        return _order_id(self.api(b'Exchange_CreateConditionOrder', self.idx, symbol, side, amount, json.dumps(condition), _t(JoinArgs(extra))))

    def ModifyConditionOrder(self, orderId, side, amount, condition, *extra):
        return _order_id(self.api(b'Exchange_ModifyConditionOrder', self.idx, orderId, side, amount, json.dumps(condition), _t(JoinArgs(extra))))

    def GetConditionOrders(self, symbol=''):
        return self._rated_all(self.api(b'Exchange_GetOrders', self.idx, symbol, True), _ORDER_PX)

    def GetHistoryConditionOrders(self, symbol='', since=0, limit = 0):
        if isinstance(symbol, int):
            limit = since
            since = symbol
            symbol = ''
        return self._rated_all(self.api(b'Exchange_GetHistoryOrders', self.idx, symbol, True, since, limit), _ORDER_PX)

    def GetConditionOrder(self, orderId):
        return self._rated(self.api(b'Exchange_GetOrder', self.idx, orderId, True), _ORDER_PX)

    def CancelConditionOrder(self, orderId, *extra):
        return self.api(b'Exchange_CancelOrder', self.idx, orderId, True, _t(JoinArgs(extra))) is True

    def Log(self, orderType, price, amount=0, *extra):
        ret = self.api(b'Exchange_Log', self.idx, orderType, price, amount, _t(JoinArgs(extra)))
        # 撤单返回 True；买卖返回虚拟订单号 V00001（V 加 5 位递增序号）
        if orderType == 2:
            return bool(ret)
        if ret > 0:
            return 'V%05d' % int(ret)

    def GetContractType(self):
        return self.ct

    def GetPeriod(self):
        return int(self.period/1000)

    def SetContractType(self, symbol):
        # 实盘的 Python 接受完整的品种代码 "BTC_USDT.swap":同时切换交易对与合约
        # (client/sdk/legacy/python/fmz.py)。回测也照做:先切交易对,再把合约段交给引擎;
        # 合约切不成时交易对换回去,两样都保持原样。国内期货和股票的合约码不是"交易对.合约"
        # (富途 / IB 的代码自己带点),原样交给引擎。
        if '.' in symbol and self.name not in ('Futures_CTP', 'Futures_XTP', 'Futures_Futu', 'Futures_IB'):
            pair, ct = symbol.split('.', 1)
            if len(pair.split('_')) == 2 and ct:
                prev = self.currency
                if pair != prev:
                    self.SetCurrency(pair)
                r = None
                try:
                    r = self.api(b'Exchange_SetContractType', self.idx, ct)
                finally:
                    # 返回空或抛错(没有这个合约的行情)都算没切成
                    if r is None and pair != prev:
                        self.SetCurrency(prev)
                if r is None:
                    return None
                self.ct = ct
                return json.loads(r, object_hook=dic2obj) if r else True
        r = self.api(b'Exchange_SetContractType', self.idx, symbol)
        if r is None:
            return None
        self.ct = symbol
        return json.loads(r, object_hook=dic2obj) if r else True

    def SetMarginLevel(self, symbol, level=None):
        if isinstance(symbol, int) or isinstance(symbol, float):
            level, symbol = symbol, level
        if not symbol:
            symbol = ''
        return self.api(b'Exchange_SetMarginLevel', self.idx, symbol, level)

    def SetDirection(self, direction, hedgeFlag=None):
        return self.api(b'Exchange_SetDirection', self.idx, direction)

    def GetPositions(self, symbol=''):
        return _positions(self._rated_all(self.api(b'Exchange_GetPositions', self.idx, symbol), _POSITION_PX))

    def GetPosition(self, symbol=''):
        return self.GetPositions(symbol)

class Chart(object):
    def __init__(self, api, js):
        self.api = api
        self.api(b'Chart_New', json.dumps(js))

    def update(self, js):
        self.api(b'Chart_New', json.dumps(js))

    def add(self, seriesIdx, d, replaceId=None):
        obj = [seriesIdx, d]
        if replaceId is not None:
            obj.append(replaceId)
        self.api(b'Chart_Add', json.dumps(obj))

    def reset(self, keep=0):
        self.api(b'Chart_Reset', keep)

class KLineChart():
    def __init__(self, api, options={}):
        options["__isCandle"] = True
        self.chart = Chart(api, options)
        self.bar = None
        self.overlay = options.get("overlay", False)
        self.preTime = 0
        self.runtime = { "plots": [], "signals": [], "titles": {}, "count": 0 }
        
    def trim(self, obj):
        dst = {}
        for k in obj:
            if obj[k] is not None:
                dst[k] = obj[k]
        return dst
        
    def newPlot(self, obj):
        shape = self.trim(obj)
        if "overlay" not in shape:
            shape["overlay"] = self.overlay
        if shape["type"] != 'shape' and shape["type"] != 'bgcolor' and shape["type"] != 'barcolor':
            if "title" not in shape or len(shape["title"]) == 0 or shape["title"] in self.runtime["titles"]:
                shape["title"] = '<' + shape.get("title","plot") + '_' + str(self.runtime["count"]) + '>'
            self.runtime["count"] += 1
            if "title" in shape:
                self.runtime["titles"][shape["title"]] = True
        return shape
    

    def begin(self, bar):
        self.bar = bar

    def reset(self, remain=0):
        self.chart.reset(remain)
        self.preTime = 0

    def close(self, bar=None):
        if bar:
            self.bar = bar

        if self.bar["Time"] < self.preTime:
            return

        data = {
            "timestamp": self.bar["Time"],
            "open": self.bar["Open"],
            "high": self.bar["High"],
            "low": self.bar["Low"],
            "close": self.bar["Close"],
            "volume": self.bar.get("Volume", 0),
        }

        for k in ["plots", "signals"]:
            if len(self.runtime[k]) > 0:
                if "runtime" not in data:
                    data["runtime"] = {}
                data["runtime"][k] = self.runtime[k]

        if self.preTime == self.bar["Time"]:
            self.chart.add(0, data, -1)
        else:
            self.chart.add(0, data)

        self.preTime = self.bar["Time"]
        self.runtime["plots"] = []
        self.runtime["signals"] = []
        self.runtime["titles"] = {}
        self.runtime["count"] = 0

    def plot(self, series=None, title=None, color=None, linewidth=1, style="line", trackprice=None, histbase=0, offset=0, join=False, editable=False, show_last=None, display ="all", overlay=None):
        if series is None or self.bar["Time"] < self.preTime:
            return

        self.runtime["plots"].append(self.newPlot({
            "series": series,
            "overlay": overlay,
            "title": title,
            "join": join,
            "color": color,
            "histbase": histbase,
            "type": style,
            "lineWidth": linewidth,
            "display": display,
            "offset": offset
        }))
        return len(self.runtime["plots"]) - 1

    def barcolor(self, color, offset=None, editable=False, show_last=None, title=None, display="all"):
        if display != "all" or self.bar["Time"] < self.preTime:
            return
        self.runtime["plots"].append(self.newPlot({
            "type": 'barcolor',
            "title": title,
            "color": color,
            "offset": offset,
            "showLast": show_last,
            "display": display
        }))
        
    def plotarrow(self, series, title=None, colorup="#00ff00",
        colordown = "#ff0000",
        offset = 0,
        minheight = 5,
        maxheight = 100,
        editable = False, show_last=None, display = "all", overlay = None):
        if display != "all" or self.bar["Time"] < self.preTime:
            return

        self.runtime["plots"].append(self.newPlot({
            "series": series,
            "title": title,
            "colorup": colorup,
            "colordown": colordown,
            "offset": offset,
            "minheight": minheight,
            "maxheight": maxheight,
            "showLast": show_last,
            "type": "shape",
            "style": "arrow",
            "display": display,
            "overlay": overlay
        }))
        
    def hline(self, price, title = None, color = None, linestyle = "dashed", linewidth = None, editable = False, display = "all", overlay = None):
        if display != "all" or self.bar["Time"] < self.preTime:
            return
        
        self.runtime["plots"].append(self.newPlot({
            "title": title,
            "price": price,
            "overlay": overlay,
            "color": color,
            "type": 'hline',
            "lineStyle": linestyle,
            "lineWidth": linewidth,
            "display": display
        }))
        return len(self.runtime["plots"]) - 1


    def bgcolor(self, color, offset=None, editable=None, show_last=None, title=None, display = "all", overlay=None):
        if display != "all" or self.bar["Time"] < self.preTime:
            return
        self.runtime["plots"].append(self.newPlot({
                "title": title,
                "overlay": overlay,
                "color": color,
                "type": 'bgcolor',
                "showLast": show_last,
                "offset": offset
            }))
    

    def plotchar(self, series, title=None, char=None, location = "abovebar", color=None, offset=None, text=None, textcolor=None, editable=None, size = "auto", show_last=None, display="all", overlay=None):
        if (location != "absolute" and series is None) or (location == "absolute" and series is None) or char is None or self.bar["Time"] < self.preTime:
            return

        self.runtime["plots"].append(self.newPlot({
            "overlay": overlay,
            "type": "shape",
            "style": "char",
            "char": char,
            "series": series,
            "location": location,
            "color": color,
            "offset": offset,
            "size": size,
            "text": text,
            "textColor": textcolor
        }))


 
    def plotshape(self, series, title=None, style=None, location="abovebar", color=None, offset=None, text=None, textcolor=None, editable=None, size = "auto", show_last=None, display="all", overlay=None):
        if (location != "absolute" and series is None) or (location == "absolute" and series is None) or self.bar["Time"] < self.preTime:
            return
        
        self.runtime["plots"].append(self.newPlot({
            "type": "shape",
            "overlay": overlay,
            "title": title,
            "size": size,
            "style": style,
            "series": series,
            "location": location,
            "color": color,
            "offset": offset,
            "text": text,
            "textColor": textcolor
        }))

    def plotcandle(self, open, high, low, close, title=None, color=None, wickcolor=None, editable=None, show_last=None, bordercolor=None, display="all", overlay=None):
        if display != "all" or self.bar["Time"] < self.preTime:
            return
 
        self.runtime["plots"].append(self.newPlot({
            "price": high,
            "open": open,
            "high": high,
            "low": low,
            "close": close,
            "title": title,
            "color": color,
            "wickColor": wickcolor,
            "showLast": show_last,
            "borderColor": bordercolor,
            "type": "candle",
            "display": display,
            "overlay": overlay,
        }))

    def fill(self, plot1, plot2, color=None, title=None, editable=None, show_last=None, fillgaps=None, display="all"):
        if self.bar["Time"] < self.preTime:
            return
        if plot1 >= 0 and plot2 >= 0 and plot1 < len(self.runtime["plots"]) and plot2 < len(self.runtime["plots"]) and display == "all":
            dst = self.runtime["plots"][plot1]
            if "fill" not in dst:
                dst["fill"] = []
            dst["fill"].append(self.trim({
                "value": self.runtime["plots"][plot2]["series"],
                "color": color,
                "showLast": show_last
            }))

    def signal(self, direction, price, qty, id=None):
        if self.bar["Time"] < self.preTime:
            return
        task = {
            "id": id or direction,
            "avgPrice": price,
            "qty": qty
        }
        if direction == "buy" or direction == "long":
            task["direction"] = "long"
        elif direction == "sell" or direction == "short":
            task["direction"] = "short"
        elif direction == "closesell" or direction == "closeshort":
            task["direction"] = "close"
            task["closeDirection"] = "short"
        elif direction == "closebuy" or direction == "closelong":
            task["direction"] = "close"
            task["closeDirection"] = "long"
            
        if task["direction"] or task["closeDirection"]:
            self.runtime["signals"].append(task)

def periodToMs(s, default):
    period = default
    if len(s) < 2:
        return period
    tmp = int(s[:-1])
    c = s[-1]
    if c == 'd':
        period = tmp * 60000 * 60 * 24
    elif c == 'm':
        period = tmp * 60000
    elif c == 'm':
        period = tmp * 60000
    return period

def parseTask(s):
    settings = s
    dic = {}
    for line in settings.split('\n'):
        line = line.strip()
        if ':' not in line:
            continue
        arr = line.split(':', 1)
        if len(arr) == 2:
            k = arr[0].strip()
            v = arr[1].strip()
            dic[k] = v
    pnl = dic.get('pnl', 'true')
    dataServer = dic.get('dataServer', DATASERVER)
    period = periodToMs(dic.get('period', '1h'), 60000 * 60)
    basePeriod = periodToMs(dic.get('basePeriod', ''), 0)

    exchanges = []
    for e in json.loads(dic.get('exchanges', '[]')):
        arr = e['currency'].upper().split('_')
        if len(arr) == 1:
            arr.append('CNY' if 'CTP' in e['eid'] else 'USD')
        if basePeriod == 0:
            basePeriod = 60000 * 60
            if period == 86400000:
                basePeriod = 60000 * 60
            elif period == 3600000:
                basePeriod = 60000 * 30
            elif period == 1800000:
                basePeriod = 60000 * 15
            elif period == 900000:
                basePeriod = 60000 * 5
            elif period == 300000:
                basePeriod = 60000
        feeDef = {
            'Huobi': [150, 200],
            'OKX': [150, 200],
            'Binance': [150, 200],
            'Futures_BitMEX': [8, 10],
            'Futures_OKX': [30, 30],
            'Futures_HuobiDM': [30, 30],
            'Futures_CTP': [25, 25],
            'Futures_XTP': [30, 130],
        }
        if e['eid'] == "Futures_CTP":
            dataServer = "http://q.youquant.com"

        fee = e.get('fee')
        if fee is None:
            fee = feeDef.get(e['eid'], [2000, 2000])
        else:
            fee = [int(fee[0]*10000), int(fee[1]*10000)]

        cfg = {
            "Balance": e.get('balance', 10000.0),
            "Stocks": e.get('stocks', 3.0),
            "BaseCurrency": arr[0],
            "QuoteCurrency": arr[1],
            "BasePeriod": basePeriod,
            "FeeDenominator": 6,
            "FeeMaker": fee[0],
            "FeeTaker": fee[1],
            "FeeMin": e.get('feeMin', 0),
            "Id": e['eid'],
            "Label": e['eid']
        }
        if e.get('maintenanceMargin') is not None:
            cfg["MaintenanceMargin"] = float(e['maintenanceMargin'])
        exchanges.append(cfg)

    options = {
        "DataServer": dataServer,
		"MaxChartLogs": 800,
		"MaxProfitLogs": 800,
		"MaxRuntimeLogs": 800,
		"NetDelay": 200,
		"Period": period,
		"RetFlags": BT_Status | BT_Indicators | BT_Accounts | BT_Chart | BT_RuntimeLogs | BT_ProfitLogs,
		"TimeBegin": int(time.mktime(datetime.datetime.strptime(dic.get('start', '2019-02-01 00:00:00'), "%Y-%m-%d %H:%M:%S").timetuple())),
		"TimeEnd": int(time.mktime(datetime.datetime.strptime(dic.get('end', '2019-02-10 00:00:00'), "%Y-%m-%d %H:%M:%S").timetuple())),
		"UpdatePeriod": 5000
	}
    snapshotPeriod = 86400
    testRange = options['TimeEnd'] - options['TimeBegin']
    if testRange / 3600 <= 2:
        snapshotPeriod = 60
    elif testRange / 86400 <= 2:
        snapshotPeriod = 300
    elif testRange / 86400 < 30:
        snapshotPeriod = 3600
    options['SnapshotPeriod'] = snapshotPeriod * 1000
    if pnl == 'true':
        options['RetFlags'] |= BT_Accounts_PnL
    return {'Exchanges': exchanges, 'Options': options}

def loadEngine(dataServer):
    '''引擎库：./depends 里有就用它，否则从数据服务下载（按平台名，本地有缓存），返回 (库, 平台)'''
    osName = platform.system()
    archName = platform.architecture()[0]
    # processor() is "arm" only on macOS; Linux reports "aarch64"/"armv7l" (or "")
    machine = platform.machine().lower()
    if platform.processor() == "arm" or machine.startswith("arm") or machine.startswith("aarch"):
        archName = 'arm64' if archName == '64bit' else 'arm'
    platformName = '%s/%s' % (osName.lower(), archName)
    soName = 'backtest_py_%s_%s.so' % (osName.lower(), archName)
    crcFile = 'md5.json'
    loader = os.path.join("./depends", soName)
    if not os.path.exists(loader):
        hdic = {}
        tmpCache = getCacheDir()
        js = os.path.join(tmpCache, crcFile)
        if os.path.exists(js):
            b = open(js, 'rb').read()
            if taskUUID() is None or "31d2e874809cee2885338ea055e81ae8" in str(b):
                hdic = json_loads(b)
        loader = os.path.join(tmpCache, soName)
        update = False
        if not os.path.exists(loader):
            update = True
        else:
            old = md5.md5(open(loader, 'rb').read()).hexdigest()
            if old != hdic.get(soName, None):
                update = True
                backup = os.path.join(tmpCache, old)
                try:
                    os.rename(loader, backup)
                    os.remove(backup)
                except:
                    pass
        if update:
            writeAtomic(loader, httpGet(dataServer + "/dist/depends/" + soName))
            writeAtomic(js, httpGet(dataServer + "/dist/depends/" + crcFile))
    else:
        print("load from debug mode", loader)
    lib = ctypes.CDLL(os.path.abspath(loader))
    if not hasattr(lib, 'api_call'):
        # 旧引擎库（站点 /dist/depends/ 或本地缓存里还是旧版）：接口不同，用不了
        raise Exception('backtest engine library %s is an old version (no api_call); update /dist/depends/ on the data server, or delete the cached file and run again' % loader)
    return lib, platformName

class Templates():
    pass

class VCtx(object):
    def __init__(self, task = None, autoRun=False, gApis = None, progressCallback=None):
        self._joinResult = None
        self.gs = threading.Lock()
        if gApis is None:
            if __name__ == "__main__":
                gApis = globals()
            else:
                gApis = dict(inspect.getmembers(inspect.stack()[1][0]))["f_globals"]

        if task is None:
            task = parseTask(gApis['__doc__'])
        elif hasattr(task, 'upper'):
            task = parseTask(task)

        if progressCallback is not None:
            self.progressCallback = progressCallback

        self.httpGetPtr = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_char_p, ctypes.POINTER(ctypes.c_char_p), ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int))(self.httpGetCallback)
        self.progessCallbackPtr = ctypes.CFUNCTYPE(None, ctypes.c_char_p)(self.progressCallback)
        lib, self.os = loadEngine(task['Options'].get('DataServer'))
        lib.api_backtest.restype = ctypes.c_void_p
        ctx = ctypes.c_void_p(lib.api_backtest(safe_str(json.dumps(task)), self.httpGetPtr, self.progessCallbackPtr, None))
        if not ctx:
            raise Exception('Initialize backtest engine error')
        self.ctx = ctx
        self.lib = lib
        self.api = _Api(lib, ctx)
        self.cache = {}
        self.kvdb = {}
        self.cRetryDelay = 3000
        # HOOK
        exchanges = []
        i = 0
        for ele in task["Exchanges"]:
            exchanges.append(Exchange(self.api, i, task["Options"], ele))
            i += 1

        for k in dir(self):
            if k.startswith('g_'):
                gApis[k[2:]] = getattr(self, k)

        self.realTime = time.time
        time.time = self.g_PyTime
        gApis['__name__'] = '__main__'
        gApis["TA"] = TAInstance(self._logTA)
        gApis['exchanges'] = exchanges
        gApis['ctx'] = Ctx(self.api)
        # 名字写死：混淆后 cls.__name__ 不是策略看到的名字
        for name, cls in (('StopError', StopError), ('CtxError', CtxError), ('CtxEvent', CtxEvent), ('CtxRecord', CtxRecord),
                          ('Subscription', Subscription), ('SubscriptionList', SubscriptionList)):
            gApis[name] = cls
        gApis.update(FUTURES_OP_SET_MARGIN=0, FUTURES_OP_SET_DIRECTION=1, FUTURES_OP_SET_CONTRACT_TYPE=2,
                     FUTURES_OP_GET_POSITION=3, EXCHANGE_OP_IO_CONTROL=4, ORDER_TYPE_NONE=2)
        gApis['exchange'] = exchanges[0]
        gApis['ext'] = Templates()
        gApis['time'] = time
        gApis['null'] = None
        gApis['NaN'] = None
        gApis['true'] = True
        gApis['false'] = False
        gApis["ORDER_STATE_PENDING"] = 0
        gApis["ORDER_STATE_CLOSED"] = 1
        gApis["ORDER_STATE_CANCELED"] = 2
        gApis["ORDER_STATE_UNKNOWN"] = 3
        gApis["ORDER_TYPE_BUY"] = 0
        gApis["ORDER_TYPE_SELL"] = 1
        gApis["ORDER_OFFSET_OPEN"] = 0
        gApis["ORDER_OFFSET_CLOSE"] = 1

        gApis["ORDER_CONDITION_TYPE_OCO"] = 0
        gApis["ORDER_CONDITION_TYPE_TP"] = 1
        gApis["ORDER_CONDITION_TYPE_SL"] = 2
        gApis["ORDER_CONDITION_TYPE_GENERIC"] = 3

        gApis["PD_LONG"] = 0
        gApis["PD_SHORT"] = 1
        gApis["PD_LONG_YD"] = 2
        gApis["PD_SHORT_YD"] = 3

        gApis["LOG_TYPE_BUY"] = 0
        gApis["LOG_TYPE_SELL"] = 1
        gApis["LOG_TYPE_CANCEL"] = 2
        gApis["LOG_TYPE_ERROR"] = 3
        gApis["LOG_TYPE_PROFIT"] = 4
        gApis["LOG_TYPE_LOG"] = 5
        gApis["LOG_TYPE_RESTART"] = 6

        gApis["PERIOD_M1"] = 60 * 1
        gApis["PERIOD_M3"] = 60 * 3
        gApis["PERIOD_M5"] = 60 * 5
        gApis["PERIOD_M15"] = 60 * 15
        gApis["PERIOD_M30"] = 60 * 30
        gApis["PERIOD_H1"]  = 60 * 60
        gApis["PERIOD_H2"]  = 60 * 60 * 2
        gApis["PERIOD_H4"]  = 60 * 60 * 4
        gApis["PERIOD_H6"]  = 60 * 60 * 6
        gApis["PERIOD_H12"]  = 60 * 60 * 12
        gApis["PERIOD_D1"]  = 60 * 60 * 24
        gApis["PERIOD_D3"]  = 60 * 60 * 24 * 3
        gApis["PERIOD_W1"]  = 60 * 60 * 24  * 7

        if autoRun:
            try:
                gApis['main']()
            except EOFError:
                pass
            self.Join()

    def httpGetCallback(self, path, ptr_buf, ptr_size, ptr_need_free):
        # 普通行情为 GET；HttpQuery/Mail 在换行后附带 JSON 选项，按 POST 发送（同 JS worker、云端 loader），不缓存
        url = path.decode('utf8')
        body = None
        if '\n' in url:
            url, body = url.split('\n', 1)
        cacheFile = None if body is not None else getCacheDir()+'/http_'+md5.md5(path).hexdigest()
        data = None
        try:
            if cacheFile:
                data = readCache(cacheFile)
            if data is None:
                data = httpGet(url, body)
                if cacheFile and len(data) > 0:
                    writeAtomic(cacheFile, data)
        except urllib2.HTTPError as e:
            # 数据服务自己回的错误状态（如品种不存在）照常交给引擎；网关报上游不可达才是网络错误
            if e.code not in (502, 503, 504):
                data = httpErrorBody(e)
            else:
                data = None
                err = 'HTTP %d' % e.code
        except Exception as e:
            data = None
            err = str(e)
        if data is None:
            # 取数失败交给引擎：返回非 0，缓冲区里是错误信息
            buf = ctypes.create_string_buffer(err.encode('utf-8', 'replace'))
            ptr_size.contents.value = len(buf.value)
            ptr_need_free.contents.value = 0
            ptr_buf.contents.value = ctypes.addressof(buf)
            self.cache = {0: buf}
            return 1
        ptr_size.contents.value = len(data)
        ptr_need_free.contents.value = 0
        str_buf = ctypes.create_string_buffer(data)
        ptr_buf.contents.value = ctypes.addressof(str_buf)
        # the engine copies the body before the callback returns; keep only the latest buffer alive
        self.cache = {0: str_buf}
        return 0

    def progressCallback(self, st):
        pass

    def _logTA(self, name, args):
        self.api(b'LogTA', _t(name), _t(args))

    def g_Unix(self):
        return self.api(b'Unix')

    def g_UnixNano(self):
        return self.api(b'UnixNano')

    def g_PyTime(self):
        return float(self.g_UnixNano())/1e9

    def g_Sleep(self, n):
        self.api(b'Sleep', n)

    def g_EnableLog(self, flag = True):
        self.api(b'EnableLog', bool(flag))

    def g_Log(self, *extra):
        self.api(b'Log', _t(JoinArgs(extra)))

    def g_LogReset(self, keep = 0):
        self.api(b'LogReset', keep)

    def g_LogVacuum(self):
        pass

    def g_LogStatus(self, *extra):
        self.api(b'LogStatus', _t(JoinArgs(extra, status=True)))

    def g_LogProfit(self, profit, *extra):
        self.api(b'LogProfit', profit, _t(JoinArgs(extra)))

    def g_LogProfitReset(self, keep = 0):
        self.api(b'LogProfitReset', keep)

    def g_LogError(self, *extra):
        self.api(b'LogError', _t(JoinArgs(extra)))

    def g_Panic(self, *extra):
        self.api(b'LogError', _t(JoinArgs(extra)))
        raise EOFError()

    def g_GetLastError(self):
        return ''

    def g_MD5(self, s):
        return md5.md5(safe_str(s)).hexdigest()

    def g_HttpQuery(self, url, options=None, cookies=None, headers=None, isReturnHeader=False):
        # 同 JS 回测：经数据服务转发（选项按 POST 交给平台）；debug 时返回 {StatusCode, Length, Body, Header}。
        # 旧写法 HttpQuery(url, postData, cookies, headers, isReturnHeader)：字符串是请求体，按 POST 发送
        if isinstance(options, str) and options:
            options = {'method': 'POST', 'body': options}
        if cookies or headers or isReturnHeader:
            options = dict(options) if isinstance(options, dict) else {}
            if cookies:
                options['cookie'] = cookies
            if headers:
                options['headers'] = headers
            if isReturnHeader:
                options['debug'] = True
        ret = self.api(b'HttpQuery', url, json.dumps(options) if isinstance(options, dict) else '')
        if isinstance(options, dict) and options.get('debug'):
            obj = json.loads(ret)
            body = obj.get('body')
            ret = dic2obj({'StatusCode': obj.get('status'), 'Length': len(body) if body else 0, 'Body': body,
                           'Header': dic2obj([(k, [v]) for k, v in (obj.get('headers') or {}).items()])})
        return ret

    def g_HttpQuery_Go(self, *args):
        return AsyncRet(self.g_HttpQuery(*args))

    def g_JSONParse(self, s):
        return json.loads(s, object_hook=dic2obj)

    def g_UUID(self):
        return uuid.uuid4().hex.upper()

    def _encode(self, algo, inFmt, outFmt, data, keyFmt='', key=''):
        r = self.api(b'Ctx_Call', 'encode', json.dumps({"algo": algo, "inFmt": inFmt, "outFmt": outFmt, "data": data, "keyFmt": keyFmt, "key": key}))
        if 'e' in r:
            raise Exception(r['e'])
        return r['r']

    def g_StrDecode(self, s, charset):
        return self._encode('text.decoder.' + str(charset).lower(), 'latin1', 'string', s)

    def g_Encode(self, algo, inputFormat, outputFormat, data, keyFormat='', key=''):
        return self._encode(algo, inputFormat, outputFormat, data, keyFormat, key)

    def g_HMAC(self, algo, outputFormat, data, key):
        return self._encode(algo, 'raw', outputFormat, data, 'raw', key)

    def g_Hash(self, algo, outputFormat, data):
        return self._encode(algo, 'raw', outputFormat, data)

    def g_SysInfo(self, attr=None):
        r = json.loads(self.api(b'Ctx_Call', 'sysInfo', '')['r'], object_hook=dic2obj)
        return r if attr is None else r.get(str(attr))

    def g_EnableLogLocal(self, b):
        pass

    def g_Dial(self, *args):
        self.api(b'LiveOnly', 'Dial')

    def g_DBExec(self, *args):
        self.api(b'LiveOnly', 'DBExec')

    def g_EventLoop(self, *args):
        self.api(b'LiveOnly', 'EventLoop')

    def g_Mail(self, smtpServer='', smtpUsername='', smtpPassword='', mailTo='', title='', body=''):
        # 同 JS 回测：经数据服务转发
        return self.api(b'Mail', smtpServer, smtpUsername, smtpPassword, mailTo, title, body)

    def g_Mail_Go(self, *args):
        return AsyncRet(self.g_Mail(*args))

    def g_GetCommand(self, timeout=-1):
        # 同实盘：没有交互命令时是 None
        return None

    def g_GetMeta(self):
        return None

    def g_SetErrorFilter(self, s):
        pass

    def g_SetChannelData(self, s):
        pass

    def g_GetChannelData(self, s=''):
        return ''

    def g_GetOS(self):
        return self.os

    def g_Version(self, detail=False):
        return self.api(b'Version', bool(detail))

    def g_IsVirtual(self):
        return True

    def g_Chart(self, js):
        return Chart(self.api, js)

    def g_KLineChart(self, js={}):
        return KLineChart(self.api, js)

    def g_GetPid(self):
        return os.getpid()

    def g__Cross(self, arr1, arr2):
        if len(arr1) != len(arr2):
            raise Exception("cross array length not equal")
        n = 0
        for i in range(len(arr1)-1, -1, -1):
            if arr1[i] is None or arr2[i] is None:
                break
            if arr1[i] < arr2[i]:
                if n > 0:
                    break
                n -= 1
            elif arr1[i] > arr2[i]:
                if n < 0:
                    break
                n += 1
            else:
                break
        return n

    def g__G(self, k='__wtf__', v='__wtf__'):
        # 同实盘：存成 JSON，读回来是新的一份，字典能用 .名字 取；NaN 存成 null
        if isinstance(k, str) and k == '__wtf__':
            return 1
        elif k is None:
            self.kvdb = {}
        else:
            k = k.lower()
            if v is None:
                self.kvdb.pop(k, None)
            elif isinstance(v, str) and v == '__wtf__':
                if k in self.kvdb:
                    return json.loads(self.kvdb[k], object_hook=dic2obj, parse_constant=lambda c: None)
                return None
            else:
                self.kvdb[k] = json.dumps(v, default=str)

    def g__CDelay(self, d):
        if d > 0:
            self.cRetryDelay = d

    def g__C(self, pfn, *arg):
        while True:
            ret = pfn(*arg)
            if ret is False or ret is None:
                self.g_Sleep(self.cRetryDelay)
            else:
                return ret
    def g__D(self, date=None, fmt=None):
        if date is None:
            date = self.g_Unix()
        if fmt is None:
            fmt = '%Y-%m-%d %H:%M:%S'
        return time.strftime(fmt, time.localtime(date))

    def g__T(self, a, b=None):
        r = str(a)
        if b is not None:
            r = str(a) + '|' + str(b)
        return '[trans]'+r+'[/trans]'

    def g__N(self, n, precision=4):
        if precision < 0:
            precision_factor = 10 ** -precision
            return n - (n % precision_factor)
        else:
            small_factor = 1 / (10 ** (max(10, precision + 5)))
            return int((n + small_factor) * (10 ** precision)) / (10 ** precision)

    def Show(self):
        import matplotlib.pyplot as plt
        from matplotlib import ticker
        try:
            from IPython import get_ipython
            get_ipython().run_line_magic('matplotlib', 'inline')
            from pandas.plotting import register_matplotlib_converters
            register_matplotlib_converters()
        except:
            pass


        def data_clean(self):
            try:
                data = json.loads(self.Join().decode('utf-8'))
            except:
                return
            dic = {}
            dic['timeStamp'] = []
            dic['assets'] = []
            dic['surplus'] = []
            dic['loss'] = []
            dic['moneyUse'] = []
            dic['unit'] = ''
            lastAssets = 0
            for i in data['Snapshots']:
                if not i[1]:
                    continue
                assets = 0
                moneyUse = 0
                for pos in range(0, len(i[1])):
                    item = i[1][pos]
                    acc = data['Task']['Exchanges'][pos]
                    position = item['Symbols']
                    if position:
                        margin = 0
                        profit = 0
                        holdSpot = 0
                        diffSpot = 0
                        for code in position:
                            if 'Long' in position[code]:
                                long = position[code]['Long']
                                margin += long['Margin']
                                profit += long['Profit']
                            if 'Short' in position[code]:
                                short = position[code]['Short']
                                margin += short['Margin']
                                profit += short['Profit']
                            if 'Stocks' in position[code]:
                                holdSpot += (position[code]['Stocks'] + position[code]['FrozenStocks']) * position[code]['Last']
                                diffSpot += (position[code]['Stocks'] + position[code]['FrozenStocks'] - acc['Stocks']) * position[code]['Last']

                        for asset in item['Assets']:
                            if item['QuoteCurrency'] == 'CNY':
                                assets += asset['Amount'] + asset['FrozenAmount'] + profit + margin
                                dic['unit'] = '(CNY)'
                            elif 'Futures_' in item['Id']:
                                if item['QuoteCurrency'] == 'USDT':
                                    assets += asset['Amount'] + asset['FrozenAmount'] + profit + margin
                                    dic['unit'] = '(USDT)'
                                else:
                                    assets += asset['Amount'] + asset['FrozenAmount'] + profit + margin
                                    dic['unit'] = '(%s)' % (item["BaseCurrency"], )
                            else:
                                assets += asset['Amount'] + asset['FrozenAmount'] + holdSpot
                                margin = abs(diffSpot)
                                dic['unit'] = '(USD)'
                            moneyUse += margin / assets if assets != 0 else 0
                dic['timeStamp'].append(datetime.datetime.fromtimestamp(i[0]/1000).date())
                dic['assets'].append(assets)
                dic['moneyUse'].append(moneyUse)
                if lastAssets != 0:
                    assetsDiff = assets - lastAssets
                    if assetsDiff > 0:
                        dic['surplus'].append(assetsDiff)
                        dic['loss'].append(0)
                    elif assetsDiff < 0:
                        dic['surplus'].append(0)
                        dic['loss'].append(assetsDiff)
                    else:
                        dic['surplus'].append(0)
                        dic['loss'].append(0)
                else:
                    dic['surplus'].append(0)
                    dic['loss'].append(0)
                lastAssets = assets
            return dic

        # plt.rcParams['font.sans-serif']=['SimHei']
        plt.rcParams['axes.unicode_minus']=False 
        
        # test
        data = data_clean(self)
        if data:
            x = data['timeStamp']
            assets = data['assets']
            surplus = data['surplus']
            loss = data['loss']
            moneyUse = data['moneyUse']
            unit = data['unit']

            plt.figure(figsize=(14, 8))
            plt.subplots_adjust(left=0.090, right=0.930)
            plt.subplots_adjust(hspace=0, wspace=0) 
            ax = plt.subplot(311) 
            plt.title(u'Backtest', fontsize=18) 
            plt.grid(linestyle='--', color='#D9D9D9')  
            plt.plot(x, assets, color='#3A859E', label=u'Equity %s %f' % (unit, assets[-1]))
            plt.fill_between(x, min(assets), assets, color='#D0DBE8', alpha=.5)
            plt.legend(loc='upper left')
            ax = plt.subplot(312)
            plt.grid(linestyle='--', color='#D9D9D9')
            plt.bar(x, surplus, color='r') 
            plt.bar(x, loss, color='g') 
            plt.legend(loc='upper left', labels=[u'Win' + unit, u'Loss' + unit])
            
            ax = plt.subplot(313)
            plt.grid(linestyle='--', color='#D9D9D9')
            plt.plot(x, moneyUse, color='#EBB000', label='Utilization')
            ax.yaxis.set_major_formatter(ticker.PercentFormatter(xmax=1, decimals=1))
            plt.fill_between(x, 0, moneyUse, color='#FFFBEB', alpha=.5)
            plt.legend(loc='upper left')
            # plt.get_current_fig_manager().full_screen_toggle()
            plt.show()
        else:
            print('No data')

    def Join(self, report=False):
        self.gs.acquire()
        if self._joinResult is None:
            self.lib.api_Join.restype = ctypes.c_char_p
            r = self.lib.api_Join(self.ctx)
            # 之后其它线程再调接口一律是回测已结束（StopError），不再拿已释放的上下文进引擎
            self.api.ctx = None
            self.lib.api_Release(self.ctx)
            self._joinResult = r
        self.gs.release()
        time.time = self.realTime
        if not report:
            return self._joinResult
        import pandas as pd
        try:
            from pandas.plotting import register_matplotlib_converters
            register_matplotlib_converters()
        except:
            pass
        ret = json.loads(self._joinResult)
        pnl = []
        index = []
        margin_suffix = ''
        for ele in ret['Snapshots']:
            acc = ele[1][0]
            if not margin_suffix:
                margin_suffix = '(%s)' % (acc['MarginCurrency'], )
            pnl.append([acc['PnL'], acc['Utilization']*100])
            index.append(pd.Timestamp(ele[0], unit='ms', tz='Asia/Shanghai'))
        columns=["PnL"+margin_suffix, "Utilization(%)"]
        return pd.DataFrame(pnl, index=index, columns=columns)

class Backtest():
    def __init__(self, task, session):
        self.crash = None
        self.session = session
        self.task = task
        self.gApis = {}
        self.tpls = task['Code']
        del task['Code']
        self.ctx = VCtx(task = self.task, gApis = self.gApis, progressCallback = self.progressCallback)

    def progressCallback(self, st):
        if self.session is None:
            return
        self.session.sendall(struct.pack('!II', json_loads(st)['TaskStatus'], len(st)) + st)

    def waitStop(self, ctx):
        if self.session is None:
            return
        try:
            buf = b''
            ack = 0
            self.session.settimeout(None)
            while True:
                if ack > 0:
                    if len(buf) - 4 >= ack:
                        if buf[4:4+ack] == b'stop':
                            ctx.Join()
                            self.session.close()
                            os._exit(2)
                        break
                elif len(buf) >= 4:
                    ack, = struct.unpack('!I', buf[:4])
                    continue
                buf += self.session.recv((ack - (len(buf) - 4)) if ack > 0 else 4)
        except:
            pass

    def exit_handler(self, signum, frame):
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        self.ctx.Join()
        self.session.shutdown(socket.SHUT_RDWR)
        os._exit(0)

    def Run(self):
        signal.signal(signal.SIGINT, self.exit_handler)
        if self.session and platform.system() == 'Windows':
            t = threading.Thread(target=self.waitStop, args=(self.ctx,))
            t.setDaemon(True)
            t.start()
        try:
            initPlot = False
            tplsLen = len(self.tpls)
            for i in xrange(0, tplsLen):
                tpl = self.tpls[i]
                vv = copy.copy(self.gApis)
                for pair in tpl[1]:
                    vv[pair[0]] = pair[1]
                code = tpl[0]+"\n\nif 'init' in locals() and callable(init):\n    init()\n"
                if i == tplsLen - 1:
                    code += "\nmain()\nif 'onexit' in globals():\n    onexit()"
                if not initPlot and 'matplotlib' in code:
                    initPlot = True
                    try:
                        __import__('matplotlib').use('Agg')
                    except:
                        pass
                exec(code.replace('\r\n', '\n'), vv)
        except (EOFError, SystemExit):
            pass
        except:
            etype, value, tb = sys.exc_info()
            arr = [x for x in traceback.extract_tb(tb) if x[0] == '<string>']
            if arr:
                tList = ['Traceback (most recent call last):\n']
                tList = tList + traceback.format_list(arr)
            else:
                tList = []
            tList = tList + traceback.format_exception_only(etype, value)
            self.crash = ''.join(tList)
            self.ctx.g_LogError(self.crash)
        self.ctx.Join()
        self.session.shutdown(socket.SHUT_RDWR)

class TuningBacktest(Backtest):
    '''调优里的一组：策略自己抛错退出时在结果里另外标出来，据此把这一组算作出错'''
    def progressCallback(self, st):
        if self.crash:
            r = json_loads(st)
            if r['TaskStatus'] == 1:
                r['Crash'] = self.crash
                st = safe_str(json.dumps(r))
        Backtest.progressCallback(self, st)

def runTuningBacktest(task, session):
    TuningBacktest(task, session).Run()

# 参数调优的调度：向引擎里的核心要几组参数，每组在自己的进程里跑一次普通回测，把结果交回去，直到核心说完了。
# 构建时拼进 fmz.py 与 loader_tpl.py 的“TUNING”标记处（tools/build.py）；JavaScript 版是 glue/js/tuning.js，浏览器版在网页仓库。
#
# 每组一个新进程：策略的全局变量不会串到下一组，某一组崩溃、死循环、内存超限也不影响别的。
# Linux 上从本进程 fork，引擎库和常用的包只装载一次；其它系统另起解释器，重新执行同一份代码。
# 并发多少、谁先跑完都不影响结果，顺序由核心管。
#
# 对外（session）的消息和普通回测同一种帧 `!II 类型 长度 内容`：
#   0  状态，后到覆盖：{"TaskStatus":0,"Progress":百分数,"Tuning":{"State":核心的状态,"Running":n,"Partial":x,"Count":已送出的行数,"Elapsed":毫秒}}
#   1  终值，一次：{"TaskStatus":1,"Finished":true,"Exception":错误或空,"Tuning":核心的结果,"Count":行数,"Elapsed":毫秒}
#   2  新跑完的几组，累加：[行…]
# 云端集群只认 0 和 1：任务里 Tuning.Packed 为真时不发 2，到目前为止的所有行压缩后放在状态的
# Tuning.Packed 里（base64(zlib(JSON 数组))），服务端拆开。
# 反方向收到任何内容 = 不再找新的参数，用已有的结果去检验；断开 = 不用跑了。

import base64
import ctypes
import json
import os
import re
import select
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import zlib

# 一组最长跑多久：最慢的一组的这么多倍，至少这么多秒。超过就当它死循环，算这一组出错
TUNING_SLOW_TIMES = 20
TUNING_SLOW_MIN = 120
# 状态最快多久报一次（秒）
TUNING_TICK = 0.5
# 核心只读这几项
TUNING_KEYS = ('TaskStatus', 'Exception', 'Crash', 'Stopped', 'Summary')
# 策略用到就先在父进程里装好，fork 出来的每一组不用再装
TUNING_PACKAGES = ('numpy', 'pandas', 'talib', 'scipy', 'statsmodels', 'sklearn')

# time.time 在回测里是虚拟时间
tuningNow = time.time


def tuningMemory():
    '''这台机器的内存（字节），取不到是 0'''
    try:
        if os.name != 'nt':
            return os.sysconf('SC_PHYS_PAGES') * os.sysconf('SC_PAGE_SIZE')

        class MemoryStatus(ctypes.Structure):
            _fields_ = [('dwLength', ctypes.c_uint32), ('dwMemoryLoad', ctypes.c_uint32)] + [
                (n, ctypes.c_uint64) for n in ('total', 'b', 'c', 'd', 'e', 'f', 'g')]
        m = MemoryStatus()
        m.dwLength = ctypes.sizeof(m)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return m.total
    except Exception:
        return 0


def tuningParallel(n):
    '''同时跑几组。没指定时留一个核，每组按 1GB 内存算；指定了也不超过核数。云端总是指定的：容器里看到的是整台机器的核数'''
    try:
        n = int(n or 0)
    except (TypeError, ValueError):
        n = 0
    try:
        import multiprocessing
        cores = multiprocessing.cpu_count()
    except Exception:
        cores = 0
    if n > 0:
        return min(n, cores or 256)
    cores = cores or 2
    memory = tuningMemory()
    return max(1, min(cores - 1, int(memory >> 30) if memory else 4))


def tuningJobTask(task, job):
    '''把一组的参数、选项放进普通回测任务'''
    values = dict(((str(a[0]), a[1]), a[2]) for a in job['Args'])
    out = dict((k, task[k]) for k in task if k != 'Tuning')
    out['Id'] = job['Id']
    out['Code'] = [[c[0], [[a[0], values.get((str(c[2]), a[0]), a[1])] + list(a[2:]) for a in c[1]], c[2]] for c in task['Code']]
    out['Options'] = dict(job['Options'], DataServer=task['Options'].get('DataServer'))
    if job.get('Exchanges'):
        out['Exchanges'] = job['Exchanges']
    return out


def tuningFrame(sock, kind, obj):
    data = json.dumps(obj).encode('utf-8')
    sock.sendall(struct.pack('!II', kind, len(data)) + data)


def tuningFrames(buf):
    '''取出收全了的帧，返回 [(类型, 内容)…] 和剩下的'''
    out = []
    while len(buf) >= 8:
        kind, size = struct.unpack('!II', buf[:8])
        if len(buf) < 8 + size:
            break
        out.append((kind, buf[8:8 + size]))
        buf = buf[8 + size:]
    return out, buf


def tuningChild():
    '''每一组的进程一开始做的：让着实盘，内存不够时先结束它，父进程没了就退出，随机数各组不同'''
    try:
        os.nice(10)
    except Exception:
        pass
    if sys.platform.startswith('linux'):
        try:
            with open('/proc/self/oom_score_adj', 'w') as f:
                f.write('1000')
        except (IOError, OSError):
            pass
        try:
            ctypes.CDLL(None).prctl(1, 9)
        except Exception:
            pass
    import random
    random.seed()
    if 'numpy' in sys.modules:
        sys.modules['numpy'].random.seed()


class TuningFork(object):
    '''Linux：从本进程 fork 一份来跑 run(任务, 连接)'''

    def __init__(self, run, session):
        self.run, self.session = run, session

    def listen(self):
        return None

    def start(self, task):
        a, b = socket.socketpair()
        sys.stdout.flush()
        sys.stderr.flush()
        pid = os.fork()
        if pid == 0:
            try:
                a.close()
                self.session.close()
                signal.signal(signal.SIGINT, signal.SIG_DFL)
                tuningChild()
                self.run(task, b)
                sys.stdout.flush()
                sys.stderr.flush()
            except BaseException:
                import traceback
                try:
                    tuningFrame(b, 1, {'TaskStatus': 1, 'Error': traceback.format_exc()})
                except Exception:
                    pass
            finally:
                os._exit(0)
        b.close()
        return pid, a, None

    def stop(self, pid):
        '''结束并收尸，返回它自己退出时的状态；被这里结束的返回 None'''
        for i in range(2):
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                return -(status & 127) if status & 127 else status >> 8
            if i == 0:
                time.sleep(0.01)
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
        os.waitpid(pid, 0)
        return None


class TuningSpawn(object):
    '''其它系统：另起解释器执行同一份代码，任务从标准输入给它，结果经本机连接回来'''

    BOOT = ("import sys,json,base64\n"
            "p=json.loads(base64.b64decode(sys.stdin.readline()).decode('utf-8'))\n"
            "exec(p['source'] if sys.version_info[0]>=3 else p['source'].encode('utf-8'),{'__name__':'__main__','__trial__':p})\n")

    def __init__(self, source):
        if not source:
            raise Exception('this node is too old for parameter tuning: restart it to update')
        self.source = source if isinstance(source, str) else source.decode('utf-8')
        self.token = base64.b16encode(os.urandom(16)).decode('ascii')
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.bind(('127.0.0.1', 0))
        self.server.listen(64)

    def listen(self):
        return self.server

    def start(self, task):
        payload = {'source': self.source, 'task': task, 'port': self.server.getsockname()[1], 'token': self.token}
        opts = {}
        if os.name == 'nt':
            # 不弹黑框、低优先级
            opts['creationflags'] = 0x08000000 | 0x00004000
        p = subprocess.Popen([sys.executable, '-c', self.BOOT], stdin=subprocess.PIPE, stdout=open(os.devnull, 'w'), **opts)
        try:
            p.stdin.write(base64.b64encode(json.dumps(payload).encode('utf-8')) + b'\n')
            p.stdin.flush()
        except (IOError, OSError):
            pass
        # 标准输入一直开着：对端读到结尾就知道父进程没了
        return p, None, task['Id']

    def accept(self):
        '''一组连上来了：返回 (编号, 连接)；不认识的返回 None'''
        sock, _ = self.server.accept()
        sock.settimeout(5)
        try:
            hello = b''
            while len(hello) < 48:
                part = sock.recv(48 - len(hello))
                if not part:
                    raise IOError('closed')
                hello += part
            if hello[:32].decode('ascii') != self.token:
                raise IOError('unknown')
            sock.settimeout(None)
            return int(hello[32:]), sock
        except Exception:
            sock.close()
            return None

    def stop(self, p):
        code = p.poll()
        if code is None:
            time.sleep(0.01)
            code = p.poll()
        if code is None:
            try:
                p.kill()
            except OSError:
                pass
            p.wait()
        try:
            p.stdin.close()
        except (IOError, OSError):
            pass
        return code


def tuningTrial(trial, run):
    '''TuningSpawn 起的解释器走到这里：连回去，跑这一组'''
    def watch():
        try:
            while sys.stdin.readline():
                pass
        except Exception:
            pass
        os._exit(1)
    t = threading.Thread(target=watch)
    t.daemon = True
    t.start()
    sock = socket.create_connection(('127.0.0.1', trial['port']))
    sock.sendall(('%s%016d' % (trial['token'], trial['task']['Id'])).encode('ascii'))
    tuningChild()
    try:
        run(trial['task'], sock)
    except BaseException:
        import traceback
        try:
            tuningFrame(sock, 1, {'TaskStatus': 1, 'Error': traceback.format_exc()})
        except Exception:
            pass
    os._exit(0)


class Tuning(object):
    '''lib：带 api_tuning 的引擎库；runner：TuningFork 或 TuningSpawn'''

    def __init__(self, lib, task, session, runner):
        if not hasattr(lib, 'api_tuning'):
            raise Exception('the backtest engine library is an old version without parameter tuning')
        self.api = lib.api_tuning
        self.api.restype = ctypes.c_char_p
        self.api.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
        self.task, self.session, self.runner = task, session, runner
        self.parallel = tuningParallel(task['Tuning'].get('Parallel'))
        self.began = tuningNow()
        self.id = 0
        self.queue, self.trials, self.buf = [], {}, {}
        # 每段历史先让一组单独跑，把行情下载好，同一段的其他组再开始
        self.warm = {}
        self.slowest = 0
        self.count = 0
        # 所有行都放在状态里：每行的 JSON，和压缩好的整份（有新行就重做）
        self.pack = bool(task['Tuning'].get('Packed'))
        self.kept, self.packed = [], ''
        self.state = None
        self.done = False
        self.reported = 0
        self.dirty = True

    def core(self, method, **args):
        if self.id:
            args['Id'] = self.id
        r = json.loads(self.api(method.encode('ascii'), json.dumps(args).encode('utf-8')).decode('utf-8'))
        if 'Error' in r:
            raise Exception(r['Error'])
        return r['Ok']

    def elapsed(self):
        return int((tuningNow() - self.began) * 1000)

    def report(self, force=False):
        now = tuningNow()
        if not force and (not self.dirty or now - self.reported < TUNING_TICK):
            return
        self.reported, self.dirty = now, False
        partial = sum(t['part'] for t in self.trials.values())
        total = self.state.get('Total') or 0
        percent = min(99.0, (self.state.get('Done', 0) + partial) * 100.0 / total) if total else 0
        tuning = {'State': self.state, 'Running': len(self.trials), 'Partial': round(partial, 4), 'Count': self.count, 'Elapsed': self.elapsed()}
        if self.pack:
            if self.kept and not self.packed:
                self.packed = base64.b64encode(zlib.compress(('[' + ','.join(self.kept) + ']').encode('utf-8'))).decode('ascii')
            tuning['Packed'] = self.packed
        tuningFrame(self.session, 0, {'TaskStatus': 0, 'Status': '', 'Progress': round(percent, 2), 'Tuning': tuning})

    def publish(self):
        state = self.core('State', From=self.count)
        rows = state.pop('Rows')
        state.pop('Id', None)
        self.state = state
        if rows:
            if self.pack:
                self.kept.extend(json.dumps(r) for r in rows)
                self.packed = ''
            else:
                tuningFrame(self.session, 2, rows)
            self.count += len(rows)
        self.dirty = True

    def window(self, job):
        return '%s-%s' % (job['Options'].get('TimeBegin'), job['Options'].get('TimeEnd'))

    def fill(self):
        want = self.parallel - len(self.trials) - len(self.queue)
        if not self.done and want > 0:
            r = self.core('Next', Count=want)
            self.queue.extend(r['Jobs'])
            self.done = r['Done']
        i = 0
        while i < len(self.queue) and len(self.trials) < self.parallel:
            win = self.window(self.queue[i])
            if self.warm.get(win) == 'loading':
                i += 1
                continue
            job = self.queue.pop(i)
            self.warm.setdefault(win, 'loading')
            handle, sock, _ = self.runner.start(tuningJobTask(self.task, job))
            self.trials[job['Id']] = {'handle': handle, 'sock': sock, 'buf': b'', 'win': win, 'part': 0.0, 'began': tuningNow()}
            self.dirty = True

    def finish(self, id, result, error=None):
        t = self.trials.pop(id)
        code = self.runner.stop(t['handle'])
        if t['sock']:
            t['sock'].close()
        if result is None:
            if error is None:
                error = 'the backtest process was killed, probably out of memory' if code == -9 else 'the backtest process exited without a result (exit code %s)' % code
            result = {'Error': error}
        if result.get('Error'):
            result = {'Error': result['Error']}
            if self.warm.get(t['win']) == 'loading':
                del self.warm[t['win']]
        else:
            self.warm[t['win']] = 'ready'
            self.slowest = max(self.slowest, tuningNow() - t['began'])
            result = dict((k, result[k]) for k in TUNING_KEYS if k in result)
        self.core('Report', Job=id, Result=result)
        self.publish()

    def read(self, id):
        t = self.trials[id]
        try:
            data = t['sock'].recv(1 << 18)
        except (IOError, OSError):
            data = b''
        if not data:
            self.finish(id, None)
            return
        frames, t['buf'] = tuningFrames(t['buf'] + data)
        for kind, body in frames:
            r = json.loads(body.decode('utf-8', 'replace'))
            if kind == 1:
                self.finish(id, r)
                return
            if isinstance(r.get('Progress'), (int, float)):
                t['part'] = min(1.0, max(0.0, r['Progress'] / 100.0))
                self.dirty = True

    def step(self):
        server = self.runner.listen()
        socks = dict((t['sock'], id) for id, t in self.trials.items() if t['sock'])
        watch = list(socks) + [self.session] + ([server] if server else [])
        ready = select.select(watch, [], [], TUNING_TICK / 2)[0]
        for s in ready:
            if s is self.session:
                if not s.recv(4096):
                    raise EOFError()
                self.core('Conclude')
            elif s is server:
                got = self.runner.accept()
                if got and got[0] in self.trials:
                    self.trials[got[0]]['sock'] = got[1]
            elif socks[s] in self.trials:
                self.read(socks[s])
        now = tuningNow()
        limit = max(TUNING_SLOW_MIN, self.slowest * TUNING_SLOW_TIMES)
        for id in list(self.trials):
            t = self.trials[id]
            if t['sock'] is None and t['handle'].poll() is not None:
                # 很快就跑完的：进程已经退出，连接还在队列里等着接，下一轮再看
                if t.get('gone'):
                    self.finish(id, None)
                t['gone'] = True
            elif self.slowest > 0 and now - t['began'] > limit:
                self.finish(id, None, 'the backtest took too long')
            elif self.warm.get(t['win']) == 'loading' and now - t['began'] > TUNING_SLOW_MIN:
                # 打头的一组迟迟不完（行情很多，或者就是它死循环）：不再让别的组等它
                self.warm[t['win']] = 'slow'

    def loop(self):
        config = dict((k, v) for k, v in self.task['Tuning'].items() if k not in ('Parallel', 'Packed'))
        self.state = self.core('Open', Tuning=config, Task={'Options': self.task['Options'], 'Exchanges': self.task['Exchanges']})
        self.id = self.state.pop('Id')
        self.state.pop('Rows', None)
        while True:
            self.fill()
            self.report()
            if self.done and not self.trials and not self.queue:
                break
            self.step()
        self.report(True)
        return self.core('Result')

    def close(self):
        for t in list(self.trials.values()):
            self.runner.stop(t['handle'])

    def Run(self):
        result, error = None, ''
        try:
            result = self.loop()
            error = result.get('Error') or ''
        except (EOFError, socket.error):
            # 对端没了
            return
        except Exception as e:
            error = str(e) or type(e).__name__
        finally:
            self.close()
        try:
            tuningFrame(self.session, 1, {'TaskStatus': 1, 'Finished': True, 'Exception': error, 'Tuning': result, 'Count': self.count, 'Elapsed': self.elapsed()})
            self.session.shutdown(socket.SHUT_RDWR)
        except socket.error:
            pass


def runTuning(lib, task, session, run, source):
    '''run(任务, 连接)：在当前进程里跑一次普通回测，状态和结果写到连接上'''
    if sys.platform.startswith('linux'):
        code = '\n'.join(c[0] for c in task['Code'] if isinstance(c[0], type('')))
        for name in TUNING_PACKAGES:
            if re.search(r'(?m)^\s*(import|from)\s+(\w+\s*,\s*)*' + name + r'\b', code):
                try:
                    __import__(name)
                except Exception:
                    pass
        runner = TuningFork(run, session)
    else:
        runner = TuningSpawn(source)
    Tuning(lib, task, session, runner).Run()

class DummySession():
    def send(self, *args):
        pass
    def sendall(self, *args):
        pass
    def close(self, *args):
        pass
    def shutdown(self, *args):
        pass

if __name__ == '__main__':
    if gg.get('__trial__'):
        # 调优起的解释器：只跑一组
        tuningTrial(gg['__trial__'], runTuningBacktest)
    btUUID = taskUUID()
    session = None
    if btUUID == 'dummy':
        session = gg['s']
    else:
        session = DummySession()
    if session is not None:
        cfg = __cfg__
        if cfg.get('Tuning') and btUUID == 'dummy':
            runTuning(loadEngine(cfg['Options'].get('DataServer'))[0], cfg, session, runTuningBacktest, gg.get('__source__'))
        else:
            Backtest(cfg, session).Run()
