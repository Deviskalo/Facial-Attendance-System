import { Platform } from 'react-native';
import Zeroconf, { Service } from 'react-native-zeroconf';
import { ApiError, fetchJson, MobileHealth, normalizeApiBaseUrl } from './api';

const SERVICE_TYPE = 'faceattendance';
const QUICK_TUNNEL_HOST =
  /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.trycloudflare\.com$/;

function quickTunnelServerUrl(value: string): string | null {
  try {
    const normalized = normalizeApiBaseUrl(value);
    const parsed = new URL(normalized);
    if (normalized !== parsed.origin) return null;
    if (!QUICK_TUNNEL_HOST.test(parsed.hostname.toLowerCase())) return null;
    return normalized;
  } catch {
    return null;
  }
}

function serviceServerUrl(service: Service): string | null {
  const txt = service.txt ?? {};
  if (txt.api !== '1' || txt.scheme !== 'https') return null;

  const advertisedUrl = typeof txt.url === 'string' ? txt.url.trim() : '';
  if (advertisedUrl) {
    return quickTunnelServerUrl(advertisedUrl);
  }

  const hostname = typeof txt.hostname === 'string'
    ? txt.hostname.replace(/\.$/, '').toLowerCase()
    : '';
  if (
    !hostname ||
    !hostname.endsWith('.local') ||
    !hostname
      .split('.')
      .every((label) => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label))
  ) {
    return null;
  }
  if (!Number.isInteger(service.port) || service.port < 1 || service.port > 65535) {
    return null;
  }

  try {
    return normalizeApiBaseUrl(`https://${hostname}:${service.port}`);
  } catch (error) {
    if (error instanceof ApiError) return null;
    throw error;
  }
}

export function discoverAttendanceHost(
  onDiscovered: (serverUrl: string) => void,
  onStatus: (message: string) => void,
): () => void {
  const zeroconf = new Zeroconf();
  let active = true;
  const checkedHosts = new Set<string>();
  const retryTimers = new Set<ReturnType<typeof setTimeout>>();

  const checkHost = (serverUrl: string, attempt: number) => {
    void fetchJson<MobileHealth>(serverUrl, '/api/v1/mobile/health')
      .then((health) => {
        if (
          !active ||
          health.status !== 'ok' ||
          health.api_version !== '1' ||
          health.server_name !== 'Face Attendance Host'
        ) {
          return;
        }
        onDiscovered(serverUrl);
        onStatus(
          `Attendance host found: ${serverUrl.replace(/^https:\/\//, '')}`,
        );
      })
      .catch(() => {
        if (!active) return;
        // A new quick tunnel hostname can take a few seconds to work on DNS.
        if (attempt < 5) {
          const timer = setTimeout(() => {
            retryTimers.delete(timer);
            if (active) checkHost(serverUrl, attempt + 1);
          }, 3000);
          retryTimers.add(timer);
          return;
        }
        checkedHosts.delete(serverUrl);
        onStatus(
          'A host was found, but its HTTPS address could not be verified. Check the host internet connection or school certificate setup.',
        );
      });
  };

  const onResolved = (service: Service) => {
    const serverUrl = serviceServerUrl(service);
    if (!serverUrl || checkedHosts.has(serverUrl)) return;
    checkedHosts.add(serverUrl);
    checkHost(serverUrl, 1);
  };

  const onError = () => {
    if (active) {
      onStatus('Could not scan this Wi-Fi network. Check local-network permission.');
    }
  };

  zeroconf.on('resolved', onResolved);
  zeroconf.on('error', onError);
  onStatus('Checking local-network permission…');

  void zeroconf
    .checkLocalNetworkAccess({ timeout: 5 })
    .then((access) => {
      if (!active) return;
      if (access !== 'granted') {
        onStatus('Allow local-network access to discover the attendance host.');
        return;
      }
      onStatus('Searching for an attendance host on this Wi-Fi…');
      zeroconf.scan({ type: SERVICE_TYPE, protocol: 'tcp', domain: 'local.' });
    })
    .catch(() => {
      if (active) {
        onStatus('Could not request local-network access. Enter the HTTPS address manually.');
      }
    });

  return () => {
    active = false;
    retryTimers.forEach((timer) => clearTimeout(timer));
    retryTimers.clear();
    zeroconf.stop();
    zeroconf.removeAllListeners();
    zeroconf.removeDeviceListeners();
  };
}

export function findAttendanceHost(timeoutMs = 8000): Promise<string | null> {
  if (Platform.OS === 'web') return Promise.resolve(null);
  return new Promise((resolve) => {
    let settled = false;
    let stop: () => void = () => undefined;
    const finish = (value: string | null) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      stop();
      resolve(value);
    };
    const timer = setTimeout(() => finish(null), timeoutMs);
    try {
      stop = discoverAttendanceHost(
        (url) => finish(url),
        () => undefined,
      );
    } catch {
      finish(null);
    }
  });
}
