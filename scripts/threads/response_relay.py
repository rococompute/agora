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
        handler.send_response(response.status)
        handler.send_header("Content-Type", response.getheader("Content-Type", "text/event-stream"))
        # HTTP/1.0 close-delimited body. read1 decodes upstream chunk framing.
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.close_connection = True
        while chunk := response.read1(65536):
            handler.wfile.write(chunk)
            handler.wfile.flush()
            sent += len(chunk)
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
