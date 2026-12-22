//! Compile route-owned FastCGI parameters once. Scripts and framing come from
//! the resolver and HTTP parser, even when a route spells out nginx mappings.
use std::collections::BTreeMap;
use std::net::SocketAddr;
use std::path::{Path, PathBuf};
use std::time::Duration;

use phrust_proto::PhpRequest;
use phrust_routing::SplitPathInfo;

use super::PoolError;

const MAX_PARAM: usize = u16::MAX as usize;
const MAX_CUSTOM_BYTES: usize = 128 * 1024;

pub(super) fn pair_len(name: &str, value: &str) -> usize {
    let size = |n: usize| n + if n < 128 { 1 } else { 4 };
    size(name.len()) + size(value.len())
}

/// Optional, prevalidated settings for a single FastCGI route.
#[derive(Clone, Debug, Default)]
pub struct FastCgiOptions {
    root: Option<PathBuf>,
    pub(crate) split: Option<SplitPathInfo>,
    pub(super) connect_timeout: Option<Duration>,
    pub(super) read_timeout: Option<Duration>,
    server_name: Option<String>,
    server_port: Option<String>,
    https: bool,
    script_uri: bool,
    omit_path_info: bool,
    extra: Vec<(String, Vec<Part>)>,
}

/// Connection metadata carried directly from HTTP, outside the native PHP protocol.
pub(crate) struct RequestMeta {
    pub local: SocketAddr,
    pub remote_port: u16,
    pub protocol: &'static str,
    pub document_uri: String,
}

#[derive(Clone, Copy)]
pub(super) struct Context<'a> {
    pub root: &'a str,
    pub options: &'a FastCgiOptions,
    pub meta: Option<&'a RequestMeta>,
}

#[derive(Clone, Debug)]
enum Part {
    Literal(String),
    Var(usize),
}

// One list controls both the standard variables and the template namespace.
// The order corresponds to the values in append().
const FIELDS: [(&str, &str); 18] = [
    ("DOCUMENT_ROOT", "document_root"),
    ("SCRIPT_NAME", "fastcgi_script_name"),
    ("SCRIPT_FILENAME", "request_filename"),
    ("PATH_INFO", "fastcgi_path_info"),
    ("REQUEST_URI", "request_uri"),
    ("DOCUMENT_URI", "document_uri"),
    ("QUERY_STRING", "query_string"),
    ("REQUEST_METHOD", "request_method"),
    ("REQUEST_SCHEME", "scheme"),
    ("HTTPS", "https"),
    ("REMOTE_ADDR", "remote_addr"),
    ("REMOTE_PORT", "remote_port"),
    ("SERVER_ADDR", "server_addr"),
    ("SERVER_PORT", "server_port"),
    ("SERVER_NAME", "server_name"),
    ("SERVER_PROTOCOL", "server_protocol"),
    ("CONTENT_TYPE", "content_type"),
    ("CONTENT_LENGTH", "content_length"),
];

fn template(mut value: &str) -> Result<Vec<Part>, String> {
    let mut parts = Vec::new();
    while let Some((literal, rest)) = value.split_once('$') {
        if !literal.is_empty() {
            parts.push(Part::Literal(literal.into()));
        }
        if let Some(tail) = rest.strip_prefix('$') {
            parts.push(Part::Literal("$".into()));
            value = tail;
            continue;
        }
        let (key, tail) = if let Some(braced) = rest.strip_prefix('{') {
            braced
                .split_once('}')
                .ok_or("unfinished FastCGI variable")?
        } else {
            let end = rest
                .find(|c: char| !c.is_ascii_alphanumeric() && c != '_')
                .unwrap_or(rest.len());
            rest.split_at(end)
        };
        let key = if key == "uri" { "document_uri" } else { key };
        let index = FIELDS
            .iter()
            .position(|&(_, name)| key == name)
            .ok_or_else(|| format!("unknown FastCGI variable ${key}"))?;
        parts.push(Part::Var(index));
        value = tail;
    }
    if !value.is_empty() {
        parts.push(Part::Literal(value.into()));
    }
    Ok(parts)
}

fn ini_lines(key: &str, value: &str) -> Result<(), String> {
    if value.contains('$') || value.trim().is_empty() {
        return Err(format!("{key} requires literal INI assignments"));
    }
    for line in value.lines().map(str::trim).filter(|s| !s.is_empty()) {
        let (name, setting) = line
            .split_once('=')
            .ok_or_else(|| format!("expected name=value in {key}"))?;
        if name.trim().is_empty()
            || !name
                .trim()
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"._-".contains(&c))
        {
            return Err(format!("invalid directive in {key}"));
        }
        if key == "PHP_FLAG"
            && !matches!(
                setting.trim().to_ascii_lowercase().as_str(),
                "on" | "off" | "true" | "false" | "0" | "1" | "yes" | "no"
            )
        {
            return Err("PHP_FLAG expects boolean INI settings".into());
        }
    }
    Ok(())
}

impl FastCgiOptions {
    /// Validate trusted configuration before opening the HTTP listener.
    pub fn compile(
        root: Option<PathBuf>,
        split: Option<&str>,
        connect: Option<u32>,
        read: Option<u32>,
        mut params: BTreeMap<String, String>,
    ) -> Result<Self, String> {
        if connect == Some(0) || read == Some(0) {
            return Err("FastCGI timeouts must be positive seconds".into());
        }
        let root = root
            .map(|path| {
                if !path.is_absolute() || !path.is_dir() {
                    return Err("fastcgi.docroot must be an absolute directory".to_string());
                }
                path.canonicalize()
                    .map_err(|e| format!("cannot resolve fastcgi.docroot: {e}"))
            })
            .transpose()?;
        let mut options = Self {
            root,
            split: split
                .map(SplitPathInfo::compile)
                .transpose()
                .map_err(|e| format!("split_path_info: {e}"))?,
            connect_timeout: connect.map(|v| Duration::from_secs(v.into())),
            read_timeout: read.map(|v| Duration::from_secs(v.into())),
            ..Self::default()
        };
        if params.len() > 128
            || params.iter().map(|(k, v)| k.len() + v.len()).sum::<usize>() > MAX_CUSTOM_BYTES
        {
            return Err("FastCGI params exceed 128 entries or 128 KiB".into());
        }
        // FPM applies PHP_VALUE. Keep PHP_FLAG visible to the application as
        // well, and let explicit PHP_VALUE assignments take precedence.
        for key in ["PHP_FLAG", "PHP_VALUE"] {
            if let Some(value) = params.get(key) {
                ini_lines(key, value)?;
            }
        }
        if let Some(flags) = params.get("PHP_FLAG").cloned() {
            let value = params.entry("PHP_VALUE".into()).or_default();
            *value = format!("{}\n{}", flags.trim(), value.trim());
        }
        let mut scheme = None;
        for (name, value) in params {
            if !name.starts_with(|c: char| c.is_ascii_uppercase())
                || !name
                    .bytes()
                    .all(|b| b.is_ascii_uppercase() || b.is_ascii_digit() || b == b'_')
                || name.starts_with("HTTP_")
                || name.starts_with("FCGI_")
                || matches!(
                    name.as_str(),
                    "PHP_ADMIN_VALUE"
                        | "PHP_ADMIN_FLAG"
                        | "GATEWAY_INTERFACE"
                        | "SERVER_SOFTWARE"
                        | "PATH_TRANSLATED"
                )
                || value.contains('\0')
                || pair_len(&name, &value) > MAX_PARAM
            {
                return Err(format!("invalid or reserved FastCGI parameter {name:?}"));
            }
            if let Some(&(_, var)) = FIELDS.iter().find(|&&(field, _)| field == name)
                && (value == format!("${var}") || value == format!("${{{var}}}"))
            {
                continue;
            }
            match name.as_str() {
                "SCRIPT_FILENAME"
                    if value == "$document_root$fastcgi_script_name"
                        || value == "${document_root}${fastcgi_script_name}" => {}
                "DOCUMENT_URI" if value == "$uri" => {}
                "DOCUMENT_URI"
                    if matches!(
                        value.as_str(),
                        "$fastcgi_script_name" | "${fastcgi_script_name}"
                    ) =>
                {
                    options.script_uri = true;
                }
                "PATH_INFO" if value.is_empty() && options.split.is_none() => {
                    options.omit_path_info = true;
                }
                "REDIRECT_STATUS" if value == "200" => {}
                "REDIRECT_STATUS" => return Err("REDIRECT_STATUS is fixed at 200".into()),
                "REQUEST_SCHEME" | "HTTPS" => {
                    let secure = match (name.as_str(), value.as_str()) {
                        ("REQUEST_SCHEME", "https") | ("HTTPS", "on" | "1") => true,
                        ("REQUEST_SCHEME", "http") | ("HTTPS", "off" | "0" | "") => false,
                        _ => return Err(format!("invalid literal {name}")),
                    };
                    if scheme.replace(secure).is_some_and(|s| s != secure) {
                        return Err("conflicting HTTPS and REQUEST_SCHEME".into());
                    }
                    options.https = secure;
                }
                "SERVER_NAME"
                    if !value.is_empty()
                        && value
                            .bytes()
                            .all(|b| b.is_ascii_alphanumeric() || b".-_:[]".contains(&b)) =>
                {
                    options.server_name = Some(value);
                }
                "SERVER_PORT" if value.parse::<u16>().is_ok_and(|n| n > 0) => {
                    options.server_port = Some(value);
                }
                _ if FIELDS.iter().any(|&(field, _)| field == name) => {
                    return Err(format!("invalid override of FastCGI parameter {name}"));
                }
                _ => options.extra.push((name, template(&value)?)),
            }
        }
        Ok(options)
    }

    /// The local filesystem root used only for the configured controller.
    pub fn controller_root(&self) -> Option<&Path> {
        self.root.as_deref()
    }

    /// Effective literal INI assignments, including any PHP_FLAG lines.
    pub fn php_value(&self) -> Option<&str> {
        self.extra
            .iter()
            .find_map(|(name, parts)| match parts.as_slice() {
                [Part::Literal(value)] if name == "PHP_VALUE" => Some(value.as_str()),
                _ => None,
            })
    }
}

pub(super) fn append(
    request: &PhpRequest,
    context: Context<'_>,
    mut param: impl FnMut(&str, &str) -> Result<(), PoolError>,
) -> Result<(), PoolError> {
    let Context {
        root,
        options,
        meta,
    } = context;
    let uri = if request.query.is_empty() {
        std::borrow::Cow::Borrowed(request.uri.as_str())
    } else {
        std::borrow::Cow::Owned(format!("{}?{}", request.uri, request.query))
    };
    let header = |name| {
        request
            .headers
            .iter()
            .find(|(k, _)| k.eq_ignore_ascii_case(name))
            .map(|(_, v)| v.as_str())
    };
    let host = header("host").unwrap_or("localhost");
    let (name, port) = host
        .rsplit_once(':')
        .filter(|(_, port)| !port.is_empty() && port.bytes().all(|b| b.is_ascii_digit()))
        .unwrap_or((host, "80"));
    let local_port = meta.map(|m| m.local.port().to_string());
    let local = meta.map(|m| m.local.ip().to_string()).unwrap_or_default();
    let remote_port = meta.map(|m| m.remote_port.to_string()).unwrap_or_default();
    let len = request.body.len().to_string();
    let values: [&str; FIELDS.len()] = [
        root,
        &request.script_name,
        &request.script_filename,
        if options.omit_path_info {
            ""
        } else {
            &request.path_info
        },
        &uri,
        if options.script_uri {
            &request.script_name
        } else {
            meta.map_or(&request.uri, |m| &m.document_uri)
        },
        &request.query,
        &request.method,
        if options.https { "https" } else { "http" },
        if options.https { "on" } else { "" },
        &request.remote_addr,
        &remote_port,
        &local,
        options
            .server_port
            .as_deref()
            .or(local_port.as_deref())
            .unwrap_or(port),
        options.server_name.as_deref().unwrap_or(name),
        meta.map_or("HTTP/1.1", |m| m.protocol),
        header("content-type").unwrap_or(""),
        &len,
    ];
    param("GATEWAY_INTERFACE", "CGI/1.1")?;
    param(
        "SERVER_SOFTWARE",
        concat!("phrust/", env!("CARGO_PKG_VERSION")),
    )?;
    param("REDIRECT_STATUS", "200")?;
    for (&(name, _), value) in FIELDS.iter().zip(values) {
        if value.is_empty()
            && matches!(
                name,
                "HTTPS" | "PATH_INFO" | "CONTENT_TYPE" | "SERVER_ADDR" | "REMOTE_PORT"
            )
        {
            continue;
        }
        param(name, value)?;
    }
    let mut left = MAX_CUSTOM_BYTES;
    let mut buf = String::new();
    for (name, parts) in &options.extra {
        buf.clear();
        left = left
            .checked_sub(name.len())
            .ok_or(PoolError::ParamsTooLarge)?;
        for part in parts {
            let text = match part {
                Part::Literal(text) => text.as_str(),
                Part::Var(index) => values[*index],
            };
            left = left
                .checked_sub(text.len())
                .ok_or(PoolError::ParamsTooLarge)?;
            buf.push_str(text);
        }
        param(name, &buf)?;
    }
    Ok(())
}
