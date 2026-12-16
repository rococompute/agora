"""Forward a budgeted model response without waiting for the last event."""
import http.client
import time


def relay(handler, connection, route, body, headers, log):
    started = time.monotonic()
    sent = 0
    response_started = False
    try:
        connection.request("POST", route, body, headers)
        response = connection.getresponse()
        response_started = True
        chunked = response.length is None and handler.request_version == "HTTP/1.1"
        if chunked:
            handler.protocol_version = "HTTP/1.1"
        handler.send_response(response.status)
        handler.send_header("Content-Type", response.getheader("Content-Type", "text/event-stream"))
        if chunked:
            handler.send_header("Transfer-Encoding", "chunked")
        elif response.length is not None:
            handler.send_header("Content-Length", str(response.length))
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.close_connection = True
        while chunk := response.read1(65536):
            if chunked:
                handler.wfile.write(f"{len(chunk):x}\r\n".encode())
            handler.wfile.write(chunk)
            if chunked:
                handler.wfile.write(b"\r\n")
            handler.wfile.flush()
            sent += len(chunk)
        if response.length:
            raise http.client.IncompleteRead(b"", response.length)
        if chunked:
            handler.wfile.write(b"0\r\n\r\n")
            handler.wfile.flush()
        log(http=response.status, bytes_sent=sent, seconds=round(time.monotonic() - started, 3))
    except (OSError, http.client.HTTPException) as exc:
        handler.close_connection = True
        log(error=type(exc).__name__, bytes_sent=sent, seconds=round(time.monotonic() - started, 3))
        if not response_started:
            try:
                handler.send_error(502, "Model broker unavailable")
            except OSError:
                pass
    finally:
        connection.close()
