//! One FastCGI v1 responder request per connection to an external PHP-FPM pool.
//! Request ID 1, no multiplexing, no FCGI_KEEP_CONN and no replay.

use std::borrow::Cow;
use std::collections::{HashMap, HashSet};
use std::io;

use hyper::header::{HeaderName, HeaderValue};
use phrust_proto::PhpRequest;
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt};
use tokio::net::UnixStream;
use tokio::sync::OwnedSemaphorePermit;

use super::params::Context;
use super::{MAX_OUTPUT, PhpResponse, PoolError};

const BEGIN_REQUEST: u8 = 1;
const END_REQUEST: u8 = 3;
const PARAMS: u8 = 4;
const STDIN: u8 = 5;
const STDOUT: u8 = 6;
const STDERR: u8 = 7;
const MAX_RECORD: usize = u16::MAX as usize;
const MAX_HEADERS: usize = 64 * 1024;

fn invalid() -> PoolError {
    io::Error::new(io::ErrorKind::InvalidData, "invalid FastCGI response").into()
}

fn record(kind: u8, len: u16) -> [u8; 8] {
    let [hi, lo] = len.to_be_bytes();
    [1, kind, 0, 1, hi, lo, 0, 0]
}

fn length(wire: &mut Vec<u8>, len: usize) {
    if len < 128 {
        wire.push(len as u8);
    } else {
        wire.extend_from_slice(&(len as u32 | 0x8000_0000).to_be_bytes());
    }
}

// PHP-FPM decodes each PARAMS record independently. Split between pairs,
// never in the middle of a name, value or length prefix.
fn request_head(request: &PhpRequest, context: Context<'_>) -> Result<Vec<u8>, PoolError> {
    let mut wire = Vec::with_capacity(1024);
    wire.extend_from_slice(&record(BEGIN_REQUEST, 8));
    wire.extend_from_slice(&[0, 1, 0, 0, 0, 0, 0, 0]); // FCGI_RESPONDER
    let mut start = wire.len();
    wire.extend_from_slice(&record(PARAMS, 0));
    let mut param = |name: &str, value: &str| -> Result<(), PoolError> {
        let len = super::params::pair_len(name, value);
        if len > MAX_RECORD {
            return Err(PoolError::ParamsTooLarge);
        }
        if wire.len() - start - 8 + len > MAX_RECORD {
            start = wire.len();
            wire.extend_from_slice(&record(PARAMS, 0));
        }
        length(&mut wire, name.len());
        length(&mut wire, value.len());
        wire.extend_from_slice(name.as_bytes());
        wire.extend_from_slice(value.as_bytes());
        let total = wire.len() - start - 8;
        wire[start + 4..start + 6].copy_from_slice(&(total as u16).to_be_bytes());
        Ok(())
    };

    super::params::append(request, context, &mut param)?;
    let connection = connection_fields(&request.headers);
    let mut http = HashMap::<String, Cow<'_, str>>::new();
    for (name, value) in &request.headers {
        let name = name.to_ascii_lowercase();
        // Keep client data in HTTP_* only, never HTTP_PROXY or unprefixed
        // FastCGI parameters. Underscores would alias hyphenated field names.
        if matches!(
            name.as_str(),
            "content-type" | "content-length" | "proxy" | "expect"
        ) || hop_by_hop(&name)
            || connection.contains(&name)
            || !name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
        {
            continue;
        }
        let sep = if name == "cookie" { "; " } else { ", " };
        http.entry(name)
            .and_modify(|s| {
                s.to_mut().push_str(sep);
                s.to_mut().push_str(value);
            })
            .or_insert(Cow::Borrowed(value));
    }
    for (name, value) in http {
        let key = format!("HTTP_{}", name.to_ascii_uppercase().replace('-', "_"));
        param(&key, &value)?;
    }
    wire.extend_from_slice(&record(PARAMS, 0));
    Ok(wire)
}

fn connection_fields(headers: &[(String, String)]) -> HashSet<String> {
    headers
        .iter()
        .filter(|(k, _)| k.eq_ignore_ascii_case("connection"))
        .flat_map(|(_, v)| v.split(',').map(|s| s.trim().to_ascii_lowercase()))
        .collect()
}

fn hop_by_hop(name: &str) -> bool {
    matches!(
        name,
        "connection"
            | "keep-alive"
            | "proxy-connection"
            | "proxy-authenticate"
            | "proxy-authorization"
            | "te"
            | "trailer"
            | "transfer-encoding"
            | "upgrade"
    )
}

async fn send(
    mut writer: impl AsyncWrite + Unpin,
    request: &PhpRequest,
    context: Context<'_>,
) -> Result<(), PoolError> {
    writer.write_all(&request_head(request, context)?).await?;
    for chunk in request.body.chunks(MAX_RECORD) {
        writer.write_all(&record(STDIN, chunk.len() as u16)).await?;
        writer.write_all(chunk).await?;
    }
    writer.write_all(&record(STDIN, 0)).await?;
    Ok(())
}

fn parse_headers(response: &mut PhpResponse, end: usize) -> Result<(), PoolError> {
    let raw = std::str::from_utf8(&response.body[..end]).map_err(|_| invalid())?;
    let mut status = None;
    for (i, line) in raw.lines().enumerate() {
        if line.is_empty() {
            if i == 0 {
                return Err(invalid());
            }
            break;
        }
        if i >= 256 {
            return Err(PoolError::TooLarge);
        }
        // cgi.rfc2616_headers may replace the CGI Status field with an HTTP status line.
        let (key, value) = match line.split_once(' ') {
            Some(("HTTP/1.0" | "HTTP/1.1", value)) if i == 0 => ("Status", value),
            _ => line.split_once(':').ok_or_else(invalid)?,
        };
        let name = HeaderName::from_bytes(key.as_bytes()).map_err(|_| invalid())?;
        let value = value.trim_matches([' ', '\t']);
        HeaderValue::from_str(value).map_err(|_| invalid())?;
        if name.as_str() == "status" {
            let code = value.split_ascii_whitespace().next().ok_or_else(invalid)?;
            let code = hyper::StatusCode::from_bytes(code.as_bytes())
                .map_err(|_| invalid())?
                .as_u16();
            if !(200..=599).contains(&code) || status.replace(code).is_some() {
                return Err(invalid());
            }
        } else {
            response.headers.push((name.to_string(), value.to_owned()));
        }
    }
    let connection = connection_fields(&response.headers);
    response.headers.retain(|(name, _)| {
        name != "content-length" && !hop_by_hop(name) && !connection.contains(name)
    });
    response.status = status.unwrap_or_else(|| {
        if response.headers.iter().any(|(k, _)| k == "location") {
            302
        } else {
            200
        }
    });
    response.body.drain(..end);
    Ok(())
}

struct ExchangeReader<R, S> {
    socket: R,
    upload: Option<S>,
    idle: Option<std::time::Duration>,
}

impl<R: AsyncRead + Unpin, S: Future<Output = Result<(), PoolError>> + Unpin> ExchangeReader<R, S> {
    async fn read_exact(&mut self, mut buf: &mut [u8]) -> Result<(), PoolError> {
        while !buf.is_empty() {
            let n = if let Some(upload) = &mut self.upload {
                // Drain early output during uploads. Start the idle clock only
                // once the upload finishes, even halfway through a record.
                tokio::select! {
                    biased;
                    n = self.socket.read(buf) => n?,
                    result = upload => {
                        result?;
                        self.upload = None;
                        continue;
                    }
                }
            } else if let Some(idle) = self.idle {
                // Each successful read resets the timeout, including partial
                // FastCGI headers and incomplete STDOUT or STDERR payloads.
                tokio::time::timeout(idle, self.socket.read(buf))
                    .await
                    .map_err(|_| PoolError::Timeout)??
            } else {
                self.socket.read_exact(buf).await?;
                break;
            };
            if n == 0 {
                return Err(io::Error::from(io::ErrorKind::UnexpectedEof).into());
            }
            buf = &mut buf[n..];
        }
        Ok(())
    }
}

async fn receive(
    socket: impl AsyncRead + Unpin,
    allocation: OwnedSemaphorePermit,
    idle: Option<std::time::Duration>,
    upload: impl Future<Output = Result<(), PoolError>>,
) -> Result<PhpResponse, PoolError> {
    tokio::pin!(upload);
    let mut reader = ExchangeReader {
        socket,
        upload: Some(upload),
        idle,
    };
    let mut response = PhpResponse {
        status: 200,
        headers: Vec::new(),
        body: Vec::new(),
        allocation,
    };
    let mut headers_done = false;
    let mut stdout_done = false;
    let mut scratch = vec![0; MAX_RECORD + u8::MAX as usize];
    loop {
        let mut header = [0; 8];
        reader.read_exact(&mut header).await?;
        let [1, kind, 0, 1, hi, lo, pad, _] = header else {
            return Err(invalid());
        };
        let len = u16::from_be_bytes([hi, lo]) as usize;
        reader
            .read_exact(&mut scratch[..len + pad as usize])
            .await?;
        let data = &scratch[..len];
        match kind {
            STDERR => continue, // Never log arbitrary PHP diagnostics or send them to a client.
            END_REQUEST if len == 8 && data[..5] == [0; 5] && headers_done => {
                // PHP-FPM can end a request without a separate empty STDOUT.
                return Ok(response);
            }
            STDOUT if !stdout_done => stdout_done = len == 0,
            _ => return Err(invalid()),
        }
        let previous = response.body.len();
        if previous + len > MAX_OUTPUT {
            return Err(PoolError::TooLarge);
        }
        // A non-power-of-two first record can otherwise make Vec double past
        // the per-request memory reservation for a near-limit response.
        let capacity = response.body.capacity();
        if capacity > MAX_OUTPUT / 2 && previous + len > capacity {
            response.body.reserve_exact(MAX_OUTPUT - previous);
        }
        response.body.extend_from_slice(data);
        if !headers_done {
            // Search only the new bytes plus a possible split delimiter.
            let raw = &response.body;
            let end = (previous.saturating_sub(2)..raw.len()).find_map(|i| {
                if raw[i..].starts_with(b"\n\r\n") {
                    Some(i + 3)
                } else if raw[i..].starts_with(b"\n\n") {
                    Some(i + 2)
                } else {
                    None
                }
            });
            if end.unwrap_or(raw.len()) > MAX_HEADERS {
                return Err(PoolError::TooLarge);
            }
            if let Some(end) = end {
                parse_headers(&mut response, end)?;
                headers_done = true;
            }
        }
    }
}

pub(super) async fn exchange(
    mut stream: UnixStream,
    request: PhpRequest,
    allocation: OwnedSemaphorePermit,
    context: Context<'_>,
    read_timeout: Option<std::time::Duration>,
    send_timeout: std::time::Duration,
) -> Result<PhpResponse, PoolError> {
    // A responder may start writing before it consumes a large request body.
    let (reader, writer) = stream.split();
    let upload = tokio::time::timeout(send_timeout, send(writer, &request, context));
    receive(reader, allocation, read_timeout, async {
        upload.await.map_err(|_| PoolError::Timeout)?
    })
    .await
}

#[cfg(test)]
mod tests {
    use super::*;
    use bytes::Buf;
    use std::sync::Arc;
    use std::time::Duration;
    use tokio::sync::Semaphore;

    fn context() -> Context<'static> {
        static OPTIONS: std::sync::OnceLock<super::super::FastCgiOptions> =
            std::sync::OnceLock::new();
        Context {
            root: "/srv/public",
            options: OPTIONS.get_or_init(Default::default),
            meta: None,
        }
    }

    fn request() -> PhpRequest {
        PhpRequest {
            method: "POST".into(),
            uri: "/admin/a%20b".into(),
            query: "x=1".into(),
            headers: Vec::new(),
            body: Vec::new(),
            remote_addr: "127.0.0.1".into(),
            script_filename: "/srv/public/release/index.php".into(),
            script_name: "/sub/index.php".into(),
            path_info: "/admin/a b".into(),
        }
    }

    fn param_len(data: &mut &[u8]) -> usize {
        if data[0] & 0x80 == 0 {
            data.get_u8() as usize
        } else {
            (data.get_u32() & 0x7fff_ffff) as usize
        }
    }

    #[test]
    fn custom_fields_expand_once_from_the_sent_cgi_values() {
        let params = [
            ("PHP_FLAG", "session.auto_start=off"),
            ("PHP_VALUE", "memory_limit=756M\nmax_execution_time=600"),
            ("SCRIPT_FILENAME", "$document_root$fastcgi_script_name"),
            ("PATH_INFO", "$fastcgi_path_info"),
            ("MAGE_RUN_CODE", "default"),
            ("SCRIPT_META", "${document_root}|${fastcgi_script_name}|$request_filename|$fastcgi_path_info"),
            ("REQUEST_META", "$request_method|$request_uri|$query_string|$uri|$document_uri|$$"),
            ("CLIENT_META", "$scheme|$https|$remote_addr|$remote_port|$server_addr|$server_port|$server_name|$server_protocol"),
            ("BODY_META", "$content_type|$content_length"),
        ].into_iter().map(|(k, v)| (k.to_owned(), v.to_owned())).collect();
        let options =
            super::super::FastCgiOptions::compile(None, None, None, None, params).unwrap();
        let meta = super::super::RequestMeta {
            local: "127.0.0.1:8123".parse().unwrap(),
            remote_port: 41312,
            protocol: "HTTP/1.0",
            document_uri: "/admin/a b".into(),
        };
        let mut req = request();
        req.query = "x=$scheme".into();
        req.headers = vec![
            ("host".into(), "shop.test:8443".into()),
            ("content-type".into(), "text/plain".into()),
        ];
        req.body = b"abc".to_vec();
        let mut vars = HashMap::new();
        super::super::params::append(
            &req,
            Context {
                options: &options,
                meta: Some(&meta),
                ..context()
            },
            |name, value| {
                assert!(vars.insert(name.to_owned(), value.to_owned()).is_none());
                Ok(())
            },
        )
        .unwrap();
        assert_eq!(
            vars["SCRIPT_META"],
            "/srv/public|/sub/index.php|/srv/public/release/index.php|/admin/a b"
        );
        assert_eq!(
            vars["REQUEST_META"],
            "POST|/admin/a%20b?x=$scheme|x=$scheme|/admin/a b|/admin/a b|$"
        );
        assert_eq!(
            vars["CLIENT_META"],
            "http||127.0.0.1|41312|127.0.0.1|8123|shop.test|HTTP/1.0"
        );
        assert_eq!(vars["BODY_META"], "text/plain|3");
        assert_eq!(vars["PHP_FLAG"], "session.auto_start=off");
        assert_eq!(
            vars["PHP_VALUE"],
            "session.auto_start=off\nmemory_limit=756M\nmax_execution_time=600"
        );
        assert_eq!(options.php_value(), Some(vars["PHP_VALUE"].as_str()));
    }

    #[test]
    fn expanded_params_share_a_bounded_budget() {
        let params = (0..4)
            .map(|i| (format!("ITEM_{i}"), "$query_string".into()))
            .collect();
        let options =
            super::super::FastCgiOptions::compile(None, None, None, None, params).unwrap();
        let mut req = request();
        req.query = "q".repeat(40_000);
        assert!(matches!(
            request_head(
                &req,
                Context {
                    options: &options,
                    ..context()
                }
            ),
            Err(PoolError::ParamsTooLarge)
        ));
    }

    #[tokio::test]
    async fn request_records_keep_pairs_intact_and_use_framed_body_length() {
        let mut req = request();
        req.body = vec![0xab; MAX_RECORD + 1];
        req.headers = [
            ("Host", "store.test:8080"),
            ("cookie", "a=1"),
            ("Cookie", "b=2"),
            ("Proxy", "ignored"),
            ("X_Test", "ignored"),
            ("Content-Length", "0"),
            ("Connection", "X-Hop"),
            ("X-Hop", "ignored"),
            ("PHP-Value", "ordinary field"),
        ]
        .map(|(k, v)| (k.into(), v.into()))
        .to_vec();
        req.headers.push(("x-large".into(), "L".repeat(40_000)));
        req.headers.push(("x-more".into(), "M".repeat(40_000)));
        let mut wire = Vec::new();
        send(&mut wire, &req, context()).await.unwrap();
        let mut raw = wire.as_slice();
        assert_eq!(
            raw.split_at(16).0,
            &[1, 1, 0, 1, 0, 8, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0]
        );
        raw.advance(16);
        let mut vars = HashMap::new();
        loop {
            assert_eq!(raw.get_u32(), 0x0104_0001);
            let len = raw.get_u16() as usize;
            assert_eq!(raw.get_u16(), 0);
            if len == 0 {
                break;
            }
            let mut params;
            (params, raw) = raw.split_at(len);
            while !params.is_empty() {
                let key = param_len(&mut params);
                let val = param_len(&mut params);
                let (name, rest) = params.split_at(key);
                let (value, rest) = rest.split_at(val);
                params = rest;
                let name = std::str::from_utf8(name).unwrap();
                let value = std::str::from_utf8(value).unwrap();
                assert!(vars.insert(name, value).is_none());
            }
        }
        assert_eq!(vars["REQUEST_URI"], "/admin/a%20b?x=1");
        assert_eq!(vars["DOCUMENT_ROOT"], "/srv/public");
        assert_eq!(vars["SCRIPT_FILENAME"], "/srv/public/release/index.php");
        assert_eq!(vars["SCRIPT_NAME"], "/sub/index.php");
        assert_eq!(vars["SERVER_PORT"], "8080");
        assert_eq!(vars["HTTP_COOKIE"], "a=1; b=2");
        assert_eq!(vars["CONTENT_LENGTH"], "65536");
        assert_eq!(vars["HTTP_PHP_VALUE"], "ordinary field");
        for key in ["HTTP_PROXY", "HTTP_X_TEST", "HTTP_X_HOP", "PHP_VALUE"] {
            assert!(!vars.contains_key(key));
        }
        assert_eq!(vars["HTTP_X_MORE"].len(), 40_000);
        assert_eq!(vars["HTTP_X_LARGE"].len(), 40_000);
        for part in req.body.chunks(MAX_RECORD) {
            assert_eq!(raw[..8], record(STDIN, part.len() as u16));
            raw.advance(8);
            assert_eq!(&raw[..part.len()], part);
            raw.advance(part.len());
        }
        assert_eq!(raw, record(STDIN, 0));
        req.headers.push(("x-limit".into(), "x".repeat(MAX_RECORD)));
        assert!(matches!(
            request_head(&req, context()),
            Err(PoolError::ParamsTooLarge)
        ));
    }

    fn frame(kind: u8, data: &[u8]) -> Vec<u8> {
        let mut wire = record(kind, data.len().try_into().unwrap()).to_vec();
        wire[6] = 3;
        wire.extend_from_slice(data);
        wire.extend_from_slice(&[0; 3]);
        wire
    }

    fn allocation() -> OwnedSemaphorePermit {
        Arc::new(Semaphore::new(MAX_OUTPUT))
            .try_acquire_many_owned(MAX_OUTPUT as u32)
            .unwrap()
    }

    async fn parse(wire: &[u8]) -> Result<PhpResponse, PoolError> {
        receive(wire, allocation(), None, std::future::ready(Ok(()))).await
    }

    #[tokio::test]
    async fn idle_timeout_resets_on_partial_headers_and_payloads() {
        let (reader, mut peer) = tokio::io::duplex(128);
        let idle = Duration::from_millis(150);
        let responder = async {
            let wire = frame(STDOUT, b"Status: 200 OK\r\n\r\nhello");
            // Both the header and the payload independently take longer
            // than the idle interval. Every individual gap is much shorter.
            for chunk in wire[..8].chunks(2).chain(wire[8..].chunks(6)) {
                tokio::time::sleep(Duration::from_millis(45)).await;
                peer.write_all(chunk).await.unwrap();
            }
            peer.write_all(&frame(END_REQUEST, &[0; 8])).await.unwrap();
        };
        let (result, ()) = tokio::join!(
            receive(reader, allocation(), Some(idle), std::future::ready(Ok(()))),
            responder
        );
        assert_eq!(result.unwrap().body, b"hello");
    }

    #[tokio::test]
    async fn idle_timeout_starts_after_upload_and_catches_stalled_records() {
        let idle = Duration::from_millis(30);
        for slice in [0, 3, 11] {
            let (reader, mut peer) = tokio::io::duplex(128);
            let wire = frame(STDOUT, b"Status: 200 OK\r\n\r\nhello");
            peer.write_all(&wire[..slice]).await.unwrap();
            let upload = async {
                tokio::time::sleep(idle * 2).await;
                Ok(())
            };
            let start = tokio::time::Instant::now();
            let result = tokio::time::timeout(
                Duration::from_secs(2),
                receive(reader, allocation(), Some(idle), upload),
            )
            .await
            .unwrap();
            assert!(matches!(result, Err(PoolError::Timeout)));
            assert!(start.elapsed() >= idle * 3);
        }
    }

    #[tokio::test]
    async fn stalled_upload_has_a_separate_send_deadline() {
        let (client, _peer) = UnixStream::pair().unwrap();
        let mut req = request();
        req.body = vec![1; 8 * 1024 * 1024];
        let result = tokio::time::timeout(
            Duration::from_secs(2),
            exchange(
                client,
                req,
                allocation(),
                context(),
                None,
                Duration::from_millis(30),
            ),
        )
        .await
        .unwrap();
        assert!(matches!(result, Err(PoolError::Timeout)));
    }

    #[tokio::test]
    async fn reads_early_output_while_writing_a_large_upload() {
        let (client, mut server) = UnixStream::pair().unwrap();
        let mut req = request();
        req.body = vec![1; 1024 * 1024];
        let mut head = vec![0; request_head(&req, context()).unwrap().len()];
        let responder = async {
            server.read_exact(&mut head).await.unwrap();
            let mut chunk = vec![2; 32 * 1024];
            server
                .write_all(&frame(STDOUT, b"HTTP/1.1 202 Accepted\r\n\r\n"))
                .await
                .unwrap();
            for _ in 0..32 {
                server.write_all(&frame(STDOUT, &chunk)).await.unwrap();
            }
            chunk.resize(MAX_RECORD, 0);
            let mut uploaded = 0;
            loop {
                let mut header = [0; 8];
                server.read_exact(&mut header).await.unwrap();
                let len = u16::from_be_bytes([header[4], header[5]]) as usize;
                if len == 0 {
                    break;
                }
                server.read_exact(&mut chunk[..len]).await.unwrap();
                uploaded += len;
            }
            assert_eq!(uploaded, 1024 * 1024);
            server
                .write_all(&frame(END_REQUEST, &[0; 8]))
                .await
                .unwrap();
        };
        let (response, ()) = tokio::time::timeout(std::time::Duration::from_secs(5), async {
            tokio::join!(
                exchange(
                    client,
                    req,
                    allocation(),
                    context(),
                    Some(Duration::from_secs(1)),
                    Duration::from_secs(3)
                ),
                responder
            )
        })
        .await
        .unwrap();
        let response = response.unwrap();
        assert_eq!(response.status, 202);
        assert_eq!(response.body.len(), 1024 * 1024);
    }

    #[tokio::test]
    async fn split_headers_ignore_stderr_and_preserve_distinct_cookies_and_binary_body() {
        let wire = [
            frame(STDOUT, b"Status: 201 Cre"),
            frame(STDERR, b"private diagnostic"),
            frame(
                STDOUT,
                b"ated\r\nSet-Cookie: a=1\r\nSet-Cookie: b=2\r\nConnection: x-hop\r\n",
            ),
            frame(STDOUT, b"X-Hop: ignored\r\nContent-Length: 1\r\n\r"),
            frame(STDOUT, b"\n\0\xff"),
            frame(STDOUT, b"abc"),
            frame(STDOUT, b""),
            frame(END_REQUEST, &[0; 8]),
        ]
        .concat();
        let response = parse(&wire).await.unwrap();
        assert_eq!(response.status, 201);
        assert_eq!(
            response.headers,
            [
                ("set-cookie".to_owned(), "a=1".to_owned()),
                ("set-cookie".to_owned(), "b=2".to_owned()),
            ]
        );
        assert_eq!(response.body, b"\0\xffabc");
    }

    #[tokio::test]
    async fn accepts_php_end_without_empty_stdout_but_requires_valid_complete_response() {
        let end = frame(END_REQUEST, &[0; 8]);
        let stdout = frame(STDOUT, b"Location: /orders\n\n");
        assert_eq!(
            parse(&[stdout.clone(), end.clone()].concat())
                .await
                .unwrap()
                .status,
            302
        );
        assert!(parse(&stdout).await.is_err());
        for mut bad in [
            frame(STDOUT, b"\r\n\r\n"),
            frame(STDOUT, b"\nStatus: 200\n\n"),
            frame(STDOUT, b"Status: 101 Switching Protocols\n\n"),
            frame(STDOUT, b"Status: invalid\n\n"),
            frame(STDOUT, b"Status: 200\nStatus: 400\n\n"),
            frame(STDOUT, b"Broken\n\n"),
            frame(STDOUT, b"X-Key: incomplete"),
            frame(STDOUT, b"X-Key: a\0b\n\n"),
        ] {
            bad.extend_from_slice(&end);
            assert!(parse(&bad).await.is_err());
        }
        for offset in [0, 1, 3, 5, 12] {
            let mut malformed = end.clone();
            malformed[offset] ^= 1;
            assert!(parse(&[stdout.clone(), malformed].concat()).await.is_err());
        }
        let too_large = [
            frame(STDOUT, &vec![b'a'; MAX_RECORD]),
            frame(STDOUT, b"ab\n\n"),
        ]
        .concat();
        assert!(matches!(parse(&too_large).await, Err(PoolError::TooLarge)));
    }
}
