//! Compile a mixed plan before starting any listeners or PHP processes.
use std::collections::{BTreeMap, HashSet};
use std::path::{Path, PathBuf};

use phrust_routing::{Policy, Resolution, RouteSpec, RouteTable, Selector};
use phrust_zygote::Isolation;
use serde::Deserialize;

use super::{Config, RequestFormat, default_children};

/// Public pool policy. Single-use lowers to an ordinary request cycle, with
/// retirement enforced independently by the PHP child and the master.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Deserialize, clap::ValueEnum)]
#[serde(rename_all = "kebab-case")]
pub enum Mode {
    Worker,
    #[default]
    RequestCycle,
    SingleUse,
    ForkPerRequest,
}

impl Mode {
    pub fn isolation(self) -> Isolation {
        match self {
            Self::Worker => Isolation::Worker,
            Self::RequestCycle | Self::SingleUse => Isolation::RequestCycle,
            Self::ForkPerRequest => Isolation::ForkPerRequest,
        }
    }

    pub fn policy(self) -> Option<Policy> {
        match self {
            Self::Worker => Some(Policy::Worker),
            Self::RequestCycle => Some(Policy::RequestCycle),
            Self::SingleUse => Some(Policy::SingleUse),
            Self::ForkPerRequest => None,
        }
    }

    pub fn default_requests_per_child(self) -> u32 {
        if self == Self::SingleUse {
            1
        } else {
            self.isolation().default_requests_per_child()
        }
    }

    fn validate(
        self,
        limit: Option<u32>,
        worker: Option<&Path>,
        format: Option<RequestFormat>,
    ) -> Result<(), String> {
        if self.policy().is_none() {
            return Err("mixed routing cannot use fork-per-request".into());
        }
        if self == Self::SingleUse && limit.is_some_and(|n| n != 1) {
            return Err("single-use requires requests_per_child = 1 or an omitted limit".into());
        }
        if self == Self::Worker {
            readable_file(worker.ok_or("worker mode requires a worker script")?)?;
        } else if worker.is_some() || format == Some(RequestFormat::Native) {
            return Err("only worker mode accepts a worker script or native input".into());
        }
        Ok(())
    }
}

#[derive(Debug, Clone, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Matcher {
    Exact(String),
    Prefix(String),
    Glob(String),
    Regex(String),
}

impl From<Matcher> for Selector {
    fn from(value: Matcher) -> Self {
        match value {
            Matcher::Exact(s) => Self::Exact(s),
            Matcher::Prefix(s) => Self::Prefix(s),
            Matcher::Glob(s) => Self::Glob(s),
            Matcher::Regex(s) => Self::Regex(s),
        }
    }
}

/// Only explicit routes may delegate to an external responder. Keep the
/// default pool and CLI modes restricted to processes we can start.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize)]
pub enum RouteMode {
    #[serde(rename = "fastcgi")]
    FastCgi,
    #[serde(untagged)]
    Process(Mode),
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct FastCgiSettings {
    docroot: Option<PathBuf>,
    split_path_info: Option<String>,
    connect_timeout: Option<u32>,
    read_timeout: Option<u32>,
    #[serde(default)]
    params: BTreeMap<String, String>,
}

fn fastcgi_settings<'de, D: serde::Deserializer<'de>>(
    deserializer: D,
) -> Result<Option<phrust_master::FastCgiOptions>, D::Error> {
    let cfg = FastCgiSettings::deserialize(deserializer)?;
    phrust_master::FastCgiOptions::compile(
        cfg.docroot,
        cfg.split_path_info.as_deref(),
        cfg.connect_timeout,
        cfg.read_timeout,
        cfg.params,
    )
    .map(Some)
    .map_err(serde::de::Error::custom)
}

/// One dispatch target, regardless of how many paths it handles.
#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Route {
    pub prefix: Option<String>,
    name: Option<String>,
    matches: Option<Vec<Matcher>>,
    methods: Option<Vec<String>>,
    pub mode: Option<RouteMode>,
    pub socket: Option<PathBuf>,
    #[serde(default, deserialize_with = "fastcgi_settings")]
    pub fastcgi: Option<phrust_master::FastCgiOptions>,
    pub index: Option<String>,
    pub worker: Option<PathBuf>,
    pub request_format: Option<RequestFormat>,
    pub requests_per_child: Option<u32>,
    #[serde(default = "default_children")]
    pub children: usize,
    pub env: Option<BTreeMap<String, String>>,
}

impl Route {
    pub(super) fn is_explicit(&self) -> bool {
        self.mode.is_some()
            || self.socket.is_some()
            || self.fastcgi.is_some()
            || self.index.is_some()
            || self.name.is_some()
            || self.methods.is_some()
            || self.matches.is_some()
            || self.requests_per_child.is_some()
    }

    pub fn label(&self) -> &str {
        self.name
            .as_deref()
            .or(self.prefix.as_deref())
            .expect("validated pool name or prefix")
    }

    fn spec(&self, default: Mode) -> Result<RouteSpec, String> {
        let mode = self
            .mode
            .ok_or("every route in a mixed plan must declare mode")?;
        let policy = match mode {
            RouteMode::Process(mode) => {
                if self.socket.is_some() || self.fastcgi.is_some() {
                    return Err("socket and fastcgi settings require mode = \"fastcgi\"".into());
                }
                mode.validate(
                    self.requests_per_child,
                    self.worker.as_deref(),
                    self.request_format,
                )?;
                mode.policy().expect("validated mixed policy")
            }
            RouteMode::FastCgi => {
                let socket = self.socket.as_deref().ok_or("fastcgi requires socket")?;
                if !socket.is_absolute()
                    || socket.file_name().is_none()
                    || std::os::unix::net::SocketAddr::from_pathname(socket).is_err()
                {
                    return Err("fastcgi requires an absolute Unix socket path".into());
                }
                if self.worker.is_some()
                    || self.request_format.is_some()
                    || self.requests_per_child.is_some()
                    || self.env.is_some()
                {
                    return Err("fastcgi cannot set worker, request_format, requests_per_child or env. Configure PHP-FPM separately".into());
                }
                Policy::FastCgi
            }
        };
        if let Some(methods) = &self.methods
            && (methods.is_empty() || default != Mode::SingleUse || policy != Policy::Worker)
        {
            return Err(
                "methods requires a nonempty worker allowlist and a single-use default".into(),
            );
        }
        if let Some(name) = &self.name
            && (matches!(name.as_str(), "" | "default" | "fallback")
                || !name
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'_' | b'-' | b'.')))
        {
            return Err(format!("invalid or reserved pool name {name:?}"));
        }
        let selectors = match (&self.prefix, &self.matches) {
            (Some(prefix), None) => vec![Selector::Prefix(prefix.clone())],
            (None, Some(entries)) if self.name.is_some() => {
                entries.iter().cloned().map(Selector::from).collect()
            }
            _ => return Err("set either prefix or a name and matches array".into()),
        };
        if self
            .env
            .iter()
            .flatten()
            .any(|(key, value)| key.is_empty() || key.contains(['=', '\0']) || value.contains('\0'))
        {
            return Err("invalid route environment variable".into());
        }
        Ok(RouteSpec {
            policy,
            selectors,
            methods: self.methods.clone().unwrap_or_default(),
        })
    }
}

fn readable_file(path: &Path) -> Result<(), String> {
    if !path.is_file() {
        return Err(format!("expected a regular file at {}", path.display()));
    }
    std::fs::File::open(path)
        .map(|_| ())
        .map_err(|e| format!("cannot read {}: {e}", path.display()))
}

impl Config {
    pub(super) fn compile_mixed(&self) -> Result<RouteTable, String> {
        let pool = &self.pool;
        if pool.direct || pool.in_process || pool.amphp || pool.preboot || self.php.boot.is_some() {
            return Err("single-use and mixed routing require master dispatch without preboot, php.boot, in-process or AMPHP".into());
        }
        pool.mode.validate(
            pool.requests_per_child,
            self.php.worker.as_deref(),
            Some(pool.request_format),
        )?;
        let root = self
            .php
            .docroot
            .as_deref()
            .ok_or("single-use and mixed routing require php.docroot")?;
        let routing = phrust_routing::Routing {
            no_execute: self.routing.no_execute.clone(),
            ..Default::default()
        };
        // Apply the same file, containment and no-execute checks as discovery,
        // even on sites that normally resolve everything to a controller.
        let controller = |root: &Path, name: &str| {
            let path = format!("/{name}");
            if name.ends_with(".php")
                && !name.contains('%')
                && phrust_routing::route_path(&path).is_some()
                && root.join(name).is_file()
                && let Resolution::Script {
                    path: resolved,
                    path_info,
                    ..
                } = phrust_routing::resolve(root, &path, &self.php.index, &routing)
                && path_info.is_empty()
            {
                return readable_file(&resolved);
            }
            Err(format!(
                "invalid, missing or disallowed PHP controller {name:?}"
            ))
        };
        controller(root, &self.php.index)?;
        if !self.routing.fallbacks.is_empty() && pool.fallback_children == 0 {
            return Err("mixed routing requires fallback_children for routing.fallback".into());
        }
        for fallback in &self.routing.fallbacks {
            controller(root, &fallback.script)?;
        }
        let mut capacity = pool.children.checked_add(pool.fallback_children);
        let mut specs = Vec::with_capacity(pool.route.len());
        let mut labels = HashSet::new();
        for (i, route) in pool.route.iter().enumerate() {
            specs.push(
                route
                    .spec(pool.mode)
                    .map_err(|e| format!("pool.route[{i}]: {e}"))?,
            );
            if !labels.insert(route.label()) {
                return Err(format!("duplicate pool.route label {:?}", route.label()));
            }
            let alternate = route.fastcgi.as_ref().and_then(|cfg| cfg.controller_root());
            if alternate.is_some() || route.index.is_some() {
                controller(
                    alternate.unwrap_or(root),
                    route.index.as_deref().unwrap_or(&self.php.index),
                )
                .map_err(|error| format!("pool.route[{i}]: {error}"))?;
            }
            capacity = capacity.and_then(|total| total.checked_add(route.children));
        }
        if !capacity.is_some_and(phrust_master::Pool::supports_concurrency) {
            return Err("invalid total process pool capacity".into());
        }
        RouteTable::compile(specs)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture(text: &str) -> String {
        text.replace(
            "fixtures/mixed",
            concat!(env!("CARGO_MANIFEST_DIR"), "/../../fixtures/mixed"),
        )
    }

    fn parse(settings: &str) -> Result<Config, String> {
        Config::parse(&fixture(&format!(
            "[php]\ndocroot='fixtures/mixed/pub'\n{settings}"
        )))
    }

    #[test]
    fn sample_compiles_to_one_target_per_pool() {
        let config = Config::decode(&fixture(include_str!(
            "../../../../fixtures/mixed/phrust.toml"
        )))
        .unwrap();
        let routes = config.validate().unwrap().unwrap();
        assert_eq!(config.pool.mode.isolation(), Isolation::RequestCycle);
        assert_eq!(config.pool.requests_per_child(), 1);
        assert_eq!(routes.select("/catalog/item", "GET"), Some(0));
        assert_eq!(routes.select("/catalog/item", "POST"), None);
        assert_eq!(routes.select("/catalog/checkout", "GET"), Some(1));
        assert_eq!(
            routes.select("/rest/en/V1/carts/mine/payment-information", "POST"),
            Some(1)
        );
        assert_eq!(routes.select("/graphql", "POST"), None);
    }

    #[test]
    fn fastcgi_requires_an_explicit_unix_socket_route() {
        let route = "[[pool.route]]\nprefix='/admin'\nmode='fastcgi'";
        let socket = "socket='/run/php/admin.sock'";
        let valid = format!("[pool]\nmode='single-use'\n{route}\n{socket}");
        let config = parse(&valid).unwrap();
        let target = &config.pool.route[0];
        assert_eq!(target.mode, Some(RouteMode::FastCgi));
        assert_eq!(target.children, 4);
        assert_eq!(
            target.socket.as_deref(),
            Some(Path::new("/run/php/admin.sock"))
        );
        let rules = config.validate().unwrap().unwrap();
        assert_eq!(rules.select("/admin/orders", "POST"), Some(0));
        assert_eq!(rules.select("/administrator", "GET"), None);
        assert!(parse("[pool]\nmode='fastcgi'").is_err());
        assert!(parse(route).is_err());
        assert!(parse(&format!("{route}\nsocket='fpm.sock'")).is_err());
        assert!(parse(&format!("{route}\nsocket='127.0.0.1:9000'")).is_err());
        assert!(parse(&format!("{route}\nsocket='/{}'", "a".repeat(256))).is_err());
        for mode in [
            "",
            "mode='single-use'",
            "mode='request-cycle'",
            "mode='worker'\nworker='fixtures/mixed/worker.php'",
        ] {
            assert!(parse(&format!("[[pool.route]]\nprefix='/x'\n{mode}\n{socket}")).is_err());
        }
        for field in [
            "children=0",
            "index='missing.php'",
            "env={}",
            "env={ APP='x' }",
            "worker='fixtures/mixed/worker.php'",
            "methods=['GET']",
            "request_format='cgi'",
            "requests_per_child=1",
            "user='php'",
            "group='php'",
        ] {
            assert!(parse(&format!("{valid}\n{field}")).is_err(), "{field}");
        }
    }

    #[test]
    fn fastcgi_rejects_bad_options_before_startup() {
        let route = "[[pool.route]]\nprefix='/shop'\nmode='fastcgi'\nsocket='/run/php/site.sock'\n[pool.route.fastcgi]\n";
        assert!(
            parse(&format!(
                "{route}docroot='fixtures/mixed/pub'\nconnect_timeout=600\nread_timeout=600"
            ))
            .is_ok()
        );
        for field in [
            "unknown=true",
            "connect_timeout=0",
            "read_timeout=0",
            "read_timeout=-1",
            "docroot='pub'",
            "docroot='fixtures/mixed/worker.php'",
            "docroot='fixtures/mixed/pub/missing'",
            "split_path_info='('",
            "split_path_info='(.+)'",
            "split_path_info='(.+)(/.+)'\nparams.PATH_INFO=''",
            "params.MAGE_MODE=1",
            "params.mage_mode='x'",
            "params.HTTP_HOST='x'",
            "params.FCGI_ROLE='x'",
            "params.CONTENT_LENGTH='10'",
            "params.SCRIPT_FILENAME='$document_root$uri'",
            "params.SCRIPT_NAME='$uri'",
            "params.PATH_INFO='$query_string'",
            "params.PHP_ADMIN_VALUE='memory_limit=64M'",
            "params.PHP_VALUE='memory_limit=$query_string'",
            "params.PHP_FLAG='session.auto_start=bad'",
            "params.PHP_VALUE='memory_limit'",
            "params.MAGE_RUN_CODE='$unrecognized'",
            "params.MAGE_MODE='${unfinished'",
            "params.SERVER_PORT='70000'",
            "params.SERVER_NAME='$request_uri'",
            "params.HTTPS='yes'",
            "params.HTTPS='on'\nparams.REQUEST_SCHEME='http'",
        ] {
            assert!(parse(&format!("{route}{field}")).is_err(), "{field}");
        }
        for mode in [
            "",
            "mode='single-use'",
            "mode='worker'\nworker='fixtures/mixed/worker.php'",
        ] {
            assert!(
                parse(&format!(
                    "[[pool.route]]\nprefix='/x'\n{mode}\n[pool.route.fastcgi]\nread_timeout=2"
                ))
                .is_err()
            );
        }
        // A controller outside the public tree still obeys no_execute.
        let nested = route.replace(
            "[pool.route.fastcgi]",
            "index='pub/static.php'\n[pool.route.fastcgi]",
        );
        let nested = format!("{nested}docroot='fixtures/mixed'");
        assert!(parse(&nested).is_ok());
        assert!(parse(&format!("[routing]\nno_execute=['/pub/']\n{nested}")).is_err());
    }

    #[test]
    fn single_use_refuses_conflicting_process_settings() {
        for key in [
            "requests_per_child=0",
            "requests_per_child=2",
            "direct=true",
            "in_process=true",
            "preboot=true",
            "amphp=true",
            "request_format='native'",
            "recycle_memory_mib=1",
            "children=9223372036854775807",
        ] {
            assert!(
                parse(&format!("[pool]\nmode='single-use'\n{key}")).is_err(),
                "{key}"
            );
        }
        for key in [
            "worker='fixtures/mixed/worker.php'",
            "boot='fixtures/mixed/worker.php'",
            "index='../worker.php'",
            "index='missing.php'",
            "index='/index.php'",
            "[routing]\nno_execute=['/']",
            "[[routing.fallback]]\nprefix='/static/'\nscript='static.php'",
        ] {
            assert!(
                parse(&format!("{key}\n[pool]\nmode='single-use'")).is_err(),
                "{key}"
            );
        }
        assert!(parse("[pool]\nmode='single-use'\nrequests_per_child=1").is_ok());
        assert!(Config::parse("[php]\nhandler='index.php'\n[pool]\nmode='single-use'").is_err());
    }

    #[test]
    fn mixed_routes_validate_the_whole_plan() {
        let single = "[pool]\nmode='single-use'\n[[pool.route]]\n";
        for route in [
            "prefix='/x'\nworker='fixtures/mixed/worker.php'",
            "prefix='/x'\nmode='fork-per-request'",
            "prefix='/x'\nmode='worker'",
            "prefix='/x'\nmode='worker'\nworker='missing.php'",
            "prefix='/x'\nmode='worker'\nworker='fixtures/mixed/worker.php'\nmethods=[]",
            "prefix='/x'\nmode='request-cycle'\nrequest_format='native'",
            "prefix='/x'\nmode='request-cycle'\nmethods=['GET']",
            "prefix='/x'\nmode='single-use'\nrequests_per_child=0",
            "prefix='/x'\nmode='single-use'\nenv={ 'x=y'='x' }",
            "prefix='/x'\nmode='single-use'\nworker='fixtures/mixed/worker.php'",
            "prefix='/x'\nmode='single-use'\nindex='../worker.php'",
            "prefix='/x'\nmode='single-use'\nindex='missing.php'",
            "prefix='/x'\nmode='single-use'\nname='fallback'",
            "prefix='/x'\nmode='single-use'\nname='default'",
            "prefix='/x'\nmode='single-use'\nname='x'\nmatches=[{prefix='/y'}]",
            "mode='single-use'\nmatches=[{exact='/pay'}]",
            "mode='single-use'\nname='x'\nmatches=[]",
            "mode='single-use'\nname='x'\nmatches=[{exact='/x',glob='/*'}]",
            "mode='single-use'\nname='x'\nmatches=[{unknown='/x'}]",
            "mode='single-use'\nname='x'\nmatches=[{regex='('}]",
            "mode='single-use'\nname='x'\nprefix='/x'\n[[pool.route]]\nmode='worker'\nname='x'\nprefix='/y'\nworker='fixtures/mixed/worker.php'",
        ] {
            assert!(parse(&format!("{single}{route}")).is_err(), "{route}");
        }
        let worker = "[[pool.route]]\nprefix='/x'\nmode='worker'\nworker='fixtures/mixed/worker.php'\nrequest_format='native'";
        assert!(parse(worker).is_ok());
        assert!(parse(&format!("{worker}\nmethods=['POST']")).is_err());
        assert!(
            parse(&format!(
                "[pool]\nmode='single-use'\n{worker}\nmethods=['POST']"
            ))
            .is_ok()
        );
    }
}
