# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from __future__ import annotations

import atexit
import multiprocessing
import socket
import threading
import time
from typing import Any, Dict, List, Optional

try:
    import numpy as np
except ImportError:  # pragma: no cover - allow pure-Python unit tests without numpy
    np = None

from module.exception import ScriptError
from module.logger import logger

_OCR_SERVER_PROCESS: Optional[multiprocessing.Process] = None
_ALLOWED_DTYPES = frozenset({"uint8", "float32", "float64", "int32", "uint16"})
_MAX_IMAGE_BYTES = 32 * 1024 * 1024  # 32 MB hard safety cap


def _normalize_address(address: str) -> str:
    if address.startswith("tcp://"):
        return address
    return f"tcp://{address}"


def _split_host_port(address: str) -> tuple[str, int]:
    addr = address.replace("tcp://", "")
    if ":" not in addr:
        return addr, 22268
    host, port = addr.rsplit(":", 1)
    return host, int(port)


def _is_port_in_use(host: str, port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.settimeout(0.5)
        s.connect((host, port))
        s.shutdown(socket.SHUT_RDWR)
        return True
    except Exception:
        return False
    finally:
        s.close()


def pack_image_payload(image: np.ndarray) -> Dict[str, Any]:
    """Serialize an ndarray without pickle so RPC never executes untrusted code."""
    arr = np.ascontiguousarray(image)
    dtype_str = str(arr.dtype)
    if dtype_str not in _ALLOWED_DTYPES:
        arr = np.ascontiguousarray(arr.astype(np.uint8))
        dtype_str = "uint8"
    raw = arr.tobytes()
    if len(raw) > _MAX_IMAGE_BYTES:
        raise ValueError(f"OCR image payload too large: {len(raw)} bytes")
    return {
        "shape": [int(dim) for dim in arr.shape],
        "dtype": dtype_str,
        "data": raw,
    }


def unpack_image_payload(payload: Dict[str, Any]) -> np.ndarray:
    """Validate and deserialize a packed ndarray payload safely (no pickle)."""
    if not isinstance(payload, dict):
        raise ValueError("Invalid OCR image payload type")
    shape = payload.get("shape")
    if shape is None:
        shape = payload.get(b"shape")
    dtype_raw = payload.get("dtype")
    if dtype_raw is None:
        dtype_raw = payload.get(b"dtype")
    dtype_str = dtype_raw.decode("ascii", "ignore") if isinstance(dtype_raw, (bytes, bytearray)) else str(dtype_raw or "")
    raw = payload.get("data")
    if raw is None:
        raw = payload.get(b"data")
    if dtype_str not in _ALLOWED_DTYPES:
        raise ValueError(f"Unsupported OCR dtype: {dtype_str!r}")
    if not isinstance(shape, (list, tuple)) or not (2 <= len(shape) <= 3):
        raise ValueError(f"Invalid OCR image shape: {shape!r}")
    dims = tuple(int(d) for d in shape)
    if any(d <= 0 or d > 16384 for d in dims):
        raise ValueError(f"OCR image dimensions out of range: {dims!r}")
    if not isinstance(raw, (bytes, bytearray)) or len(raw) > _MAX_IMAGE_BYTES:
        raise ValueError("Invalid OCR image raw buffer")
    dtype = np.dtype(dtype_str)
    expected = int(np.prod(dims)) * dtype.itemsize
    if len(raw) != expected:
        raise ValueError(f"OCR payload size mismatch: got {len(raw)}, expected {expected}")
    return np.frombuffer(raw, dtype=dtype).reshape(dims).copy()


def ensure_ocr_server_started() -> bool:
    from module.server.setting import State

    deploy_config = State.deploy_config
    if not deploy_config.StartOcrServer:
        return False

    if deploy_config.OcrServerPort:
        port = int(deploy_config.OcrServerPort)
    else:
        _, port = _split_host_port(str(deploy_config.OcrClientAddress))
    # Strictly loopback-only: never expose OCR RPC on 0.0.0.0 in --network=host mode.
    host = "127.0.0.1"

    if _is_port_in_use(host, port):
        logger.info(f"OCR server already running on {host}:{port}")
        return True

    global _OCR_SERVER_PROCESS
    if _OCR_SERVER_PROCESS is not None:
        if _OCR_SERVER_PROCESS.is_alive():
            logger.info("OCR server process already started")
            return True
        try:
            _OCR_SERVER_PROCESS.join(timeout=0.1)
        except Exception:
            pass
        _OCR_SERVER_PROCESS = None

    _OCR_SERVER_PROCESS = multiprocessing.Process(
        target=run_ocr_server,
        args=(host, port),
        name="ocr_server",
        daemon=True,
    )
    _OCR_SERVER_PROCESS.start()
    logger.info(f"Start OCR server on {host}:{port}")
    for _ in range(200):
        if _is_port_in_use(host, port):
            logger.info(f"OCR server ready on {host}:{port}")
            return True
        if not _OCR_SERVER_PROCESS.is_alive():
            logger.error("OCR server process exited unexpectedly during startup")
            return False
        time.sleep(0.1)
    logger.error(f"OCR server is not ready on {host}:{port}")
    return False


def shutdown_ocr_server(timeout: float = 2.0) -> bool:
    global _OCR_SERVER_PROCESS

    process = _OCR_SERVER_PROCESS
    if process is None:
        return False

    if not process.is_alive():
        _OCR_SERVER_PROCESS = None
        return False

    logger.info("Stopping OCR server process")
    try:
        process.terminate()
        process.join(timeout=timeout)
        if process.is_alive():
            logger.warning("OCR server process did not exit in time, force killing")
            process.kill()
            process.join(timeout=1.0)
        logger.info("OCR server process stopped")
        return True
    except Exception as e:
        logger.exception(e)
        return False
    finally:
        _OCR_SERVER_PROCESS = None


def ocr_server_status() -> Dict[str, Any]:
    """Return lightweight status of the shared local OCR RPC server (zero subprocesses)."""
    use_ocr = False
    start_ocr = False
    host = "127.0.0.1"
    port = 22268
    try:
        from module.server.setting import State

        deploy_config = getattr(State, "deploy_config", None)
        if deploy_config is not None:
            use_ocr = bool(getattr(deploy_config, "UseOcrServer", False))
            start_ocr = bool(getattr(deploy_config, "StartOcrServer", False))
            raw_addr = str(getattr(deploy_config, "OcrClientAddress", "") or "").strip()
            if raw_addr:
                parsed_host, parsed_port = _split_host_port(raw_addr)
                if parsed_host:
                    host = parsed_host
                port = parsed_port
            if getattr(deploy_config, "OcrServerPort", None):
                port = int(deploy_config.OcrServerPort)
    except Exception:
        pass

    check_host = "127.0.0.1" if host in ("", "0.0.0.0") else host
    address = f"{check_host}:{port}"

    proc = _OCR_SERVER_PROCESS
    proc_alive = bool(proc is not None and proc.is_alive())
    pid = int(proc.pid) if (proc_alive and getattr(proc, "pid", None)) else None

    if proc_alive:
        alive = True
    elif use_ocr or start_ocr:
        alive = _is_port_in_use(check_host, port)
    else:
        alive = False

    return {
        "enabled": use_ocr,
        "start_enabled": start_ocr,
        "address": address,
        "alive": alive,
        "pid": pid,
    }


def run_ocr_server(host: str, port: int) -> None:
    import zerorpc

    bind_host = "127.0.0.1" if host in ("", "0.0.0.0") else host
    server = zerorpc.Server(OcrServer(), heartbeat=None)
    server.bind(f"tcp://{bind_host}:{port}")
    server.run()


class OcrServer:
    def __init__(self) -> None:
        from module.ocr.cloud_ocr import BaiduCloudOcrClient
        from module.ocr.ppocr import TextSystem

        self.model = TextSystem()
        self.cloud = BaiduCloudOcrClient()
        self._model_lock = threading.Lock()

    def ping(self) -> bool:
        return True

    @staticmethod
    def _rotate_vertical(image: np.ndarray) -> np.ndarray:
        height, width = image.shape[0:2]
        if height * 1.0 / width >= 1.5:
            return np.rot90(image)
        return image

    def ocr_single_line(self, image_payload: Dict[str, Any]):
        image = unpack_image_payload(image_payload)
        with self._model_lock:
            result, score = self.model.ocr_single_line(image)
        return result, float(score)

    def detect_and_ocr(
        self,
        image_payload: Dict[str, Any],
        drop_score: float = 0.5,
        unclip_ratio: Optional[float] = None,
        box_thresh: Optional[float] = None,
        vertical: bool = False,
    ) -> List[Dict[str, Any]]:
        image = unpack_image_payload(image_payload)
        if not vertical:
            cloud_hits = self.cloud.try_detect_and_ocr(
                image,
                drop_score=drop_score,
                vertical=False,
            )
            if cloud_hits is not None:
                return cloud_hits
            with self._model_lock:
                results = self.model.detect_and_ocr(
                    image,
                    drop_score=drop_score,
                    unclip_ratio=unclip_ratio,
                    box_thresh=box_thresh,
                )
            return [
                {"box": r.box.tolist(), "ocr_text": r.ocr_text, "score": float(r.score)}
                for r in results
            ]

        with self._model_lock:
            text_recognizer = self.model.text_recognizer

            def vertical_text_recognizer(img_crop_list):
                img_crop_list = [self._rotate_vertical(i) for i in img_crop_list]
                return text_recognizer(img_crop_list)

            self.model.text_recognizer = vertical_text_recognizer
            try:
                results = self.model.detect_and_ocr(
                    image,
                    drop_score=drop_score,
                    unclip_ratio=unclip_ratio,
                    box_thresh=box_thresh,
                )
            finally:
                self.model.text_recognizer = text_recognizer

        return [
            {"box": r.box.tolist(), "ocr_text": r.ocr_text, "score": float(r.score)}
            for r in results
        ]


class ModelProxy:
    is_proxy = True

    def __init__(self, address: str, timeout: int = 20) -> None:
        import zerorpc

        self.address = _normalize_address(address)
        self.client = zerorpc.Client(timeout=timeout, heartbeat=None)
        try:
            self.client.connect(self.address)
            self.client.ping()
        except Exception as e:
            try:
                self.client.close()
            except Exception:
                pass
            raise ScriptError(f"OCR server connection failed: {self.address}") from e

    def close(self) -> None:
        try:
            self.client.close()
        except Exception:
            pass

    def ocr_single_line(self, image: np.ndarray):
        payload = pack_image_payload(image)
        return self.client.ocr_single_line(payload)

    def detect_and_ocr(
        self,
        image: np.ndarray,
        drop_score: float = 0.5,
        unclip_ratio: Optional[float] = None,
        box_thresh: Optional[float] = None,
        vertical: bool = False,
    ):
        payload = pack_image_payload(image)
        results = self.client.detect_and_ocr(payload, drop_score, unclip_ratio, box_thresh, vertical)
        from ppocronnx.predict_system import BoxedResult

        return [
            BoxedResult(np.array(item["box"]), None, item["ocr_text"], item["score"])
            for item in results
        ]


atexit.register(shutdown_ocr_server)
