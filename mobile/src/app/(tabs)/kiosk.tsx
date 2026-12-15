import { CameraView, useCameraPermissions } from 'expo-camera';
import { useEffect, useRef, useState } from 'react';
import { ActivityIndicator, Pressable, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { useAuth } from '../../auth/AuthProvider';
import { ApiError } from '../../lib/api';
import { ActionButton, colors, Loading, Notice } from '../../components/ui';
import { PhotoQuality, useDeviceSettings } from '../../settings/SettingsProvider';

const QUALITY: Record<PhotoQuality, number> = {
  small: 0.35,
  balanced: 0.5,
  high: 0.8,
};

type CheckInResult = {
  result: 'CHECK_IN' | 'CHECK_OUT' | 'ALREADY_MARKED' | 'UNKNOWN' | 'NO_FACE' | 'MULTIPLE_FACES';
  logged?: boolean;
  name?: string;
  employee_id?: string;
  event_type?: string;
  status?: string;
  message: string;
};

const GOOD: CheckInResult['result'][] = ['CHECK_IN', 'CHECK_OUT'];

export default function KioskScreen() {
  const { request, serverUrl } = useAuth();
  const { settings } = useDeviceSettings();
  const insets = useSafeAreaInsets();
  const cameraRef = useRef<CameraView>(null);
  const [permission, requestPermission] = useCameraPermissions();
  const [cameraReady, setCameraReady] = useState(false);
  const [scanning, setScanning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<CheckInResult | null>(null);
  const [clock, setClock] = useState(() => new Date());

  useEffect(() => {
    const timer = setInterval(() => setClock(new Date()), 30000);
    return () => clearInterval(timer);
  }, []);

  useEffect(() => {
    setCameraReady(false);
  }, [settings.cameraFacing]);

  useEffect(() => {
    if (!result || settings.autoDismissSeconds <= 0) return;
    const timer = setTimeout(() => setResult(null), settings.autoDismissSeconds * 1000);
    return () => clearTimeout(timer);
  }, [result, settings.autoDismissSeconds]);

  const scan = async () => {
    if (!cameraRef.current || scanning) return;
    setScanning(true);
    setError(null);
    setResult(null);
    try {
      // Keep skipProcessing off. With it on, the photo comes straight from the
      // sensor and can be rotated by 90, 180 or 270 degrees on some phones.
      // Expo then rotates the JPEG to the device orientation before base64.
      const photo = await cameraRef.current.takePictureAsync({
        base64: true,
        quality: QUALITY[settings.photoQuality],
        skipProcessing: false,
        shutterSound: false,
      });
      if (!photo?.base64) {
        throw new ApiError('The camera did not return a photo. Try again.');
      }
      const outcome = await request<CheckInResult>('/api/v1/mobile/kiosk/check-in', {
        method: 'POST',
        body: JSON.stringify({ image: `data:image/jpeg;base64,${photo.base64}` }),
      });
      setResult(outcome);
    } catch (cause) {
      setError(
        cause instanceof ApiError
          ? cause.message
          : 'Could not send the photo to the attendance host. Try again.',
      );
    } finally {
      setScanning(false);
    }
  };

  if (!permission) {
    return (
      <View style={styles.page}>
        <Loading label="Checking camera permission…" />
      </View>
    );
  }

  if (!permission.granted) {
    return (
      <View style={[styles.page, styles.centered]}>
        <View style={styles.card}>
          <Text style={styles.cardTitle}>Camera needed</Text>
          <Text style={styles.cardText}>
            This kiosk uses the front camera to recognize a face. Allow camera
            access to start.
          </Text>
          <ActionButton title="Allow camera" onPress={() => void requestPermission()} />
        </View>
      </View>
    );
  }

  const tone = result
    ? GOOD.includes(result.result)
      ? styles.resultGood
      : styles.resultWarn
    : null;

  return (
    <View style={styles.page}>
      <View style={[styles.header, { paddingTop: insets.top + 12 }]}>
        <Text style={styles.eyebrow} numberOfLines={1}>FACE ATTENDANCE KIOSK</Text>
        <Text style={styles.headerHint} numberOfLines={1}>
          {clock.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })} ·{' '}
          {serverUrl.replace(/^https:\/\//, '')}
        </Text>
      </View>

      <View style={styles.stage}>
        <CameraView
          key={settings.cameraFacing}
          ref={cameraRef}
          facing={settings.cameraFacing}
          onCameraReady={() => setCameraReady(true)}
          style={StyleSheet.absoluteFill}
        />
        {!cameraReady ? (
          <View style={styles.stageLoading}>
            <ActivityIndicator color={colors.accent} />
            <Text style={styles.stageLoadingText}>Starting the camera…</Text>
          </View>
        ) : null}

        {result ? (
          <View style={[styles.overlay, tone]}>
            <Text style={styles.resultName}>
              {result.name ?? (result.result === 'UNKNOWN' ? 'Not recognized' : '')}
            </Text>
            <Text style={styles.resultMessage}>{result.message}</Text>
          </View>
        ) : null}

        {scanning ? (
          <View style={styles.overlay}>
            <ActivityIndicator color={colors.accent} size="large" />
            <Text style={styles.resultMessage}>Checking your face…</Text>
          </View>
        ) : null}
      </View>

      <View style={styles.controls}>
        {error ? <Notice message={error} /> : null}
        <Pressable
          accessibilityRole="button"
          disabled={scanning || !cameraReady}
          onPress={() => void scan()}
          style={({ pressed }) => [
            styles.scanButton,
            (scanning || !cameraReady) && styles.scanButtonDisabled,
            pressed && styles.scanButtonPressed,
          ]}
        >
          <Text style={styles.scanButtonText}>
            {scanning ? 'Checking…' : result ? 'Next person' : 'Scan my face'}
          </Text>
        </Pressable>
        <Text style={styles.footer}>
          Look at the {settings.cameraFacing} camera, then tap. This kiosk marks check-in and check-out only.
        </Text>
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  page: { backgroundColor: colors.background, flex: 1 },
  centered: { justifyContent: 'center', padding: 24 },
  header: {
    alignItems: 'center',
    flexDirection: 'row',
    justifyContent: 'space-between',
    paddingHorizontal: 18,
    paddingVertical: 12,
  },
  eyebrow: { color: colors.accent, fontSize: 11, fontWeight: '900', letterSpacing: 1.6 },
  headerHint: { color: colors.muted, flexShrink: 1, fontSize: 11, marginLeft: 12 },
  stage: { backgroundColor: '#000000', flex: 1, overflow: 'hidden' },
  stageLoading: {
    alignItems: 'center',
    bottom: 0,
    left: 0,
    position: 'absolute',
    right: 0,
    top: 0,
    gap: 10,
    justifyContent: 'center',
  },
  stageLoadingText: { color: colors.muted, fontSize: 13 },
  overlay: {
    alignItems: 'center',
    bottom: 0,
    left: 0,
    position: 'absolute',
    right: 0,
    top: 0,
    backgroundColor: 'rgba(4, 10, 12, 0.84)',
    gap: 10,
    justifyContent: 'center',
    padding: 24,
  },
  resultGood: { backgroundColor: 'rgba(8, 46, 40, 0.9)' },
  resultWarn: { backgroundColor: 'rgba(46, 34, 8, 0.9)' },
  resultName: { color: colors.text, fontSize: 26, fontWeight: '800', textAlign: 'center' },
  resultMessage: { color: colors.text, fontSize: 15, lineHeight: 21, textAlign: 'center' },
  controls: { gap: 10, padding: 18, paddingBottom: 22 },
  scanButton: {
    alignItems: 'center',
    backgroundColor: colors.accent,
    borderRadius: 16,
    justifyContent: 'center',
    minHeight: 62,
  },
  scanButtonDisabled: { opacity: 0.55 },
  scanButtonPressed: { opacity: 0.85 },
  scanButtonText: { color: '#06221e', fontSize: 18, fontWeight: '900' },
  footer: { color: colors.muted, fontSize: 11, lineHeight: 16, textAlign: 'center' },
  card: {
    backgroundColor: colors.surface,
    borderColor: colors.border,
    borderRadius: 18,
    borderWidth: 1,
    gap: 12,
    padding: 20,
  },
  cardTitle: { color: colors.text, fontSize: 20, fontWeight: '800' },
  cardText: { color: colors.muted, fontSize: 14, lineHeight: 20 },
});
