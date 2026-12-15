import Constants from 'expo-constants';
import { useRouter } from 'expo-router';
import { useState } from 'react';
import { Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { useAuth } from '../../../auth/AuthProvider';
import { ActionButton, colors, Heading, Notice, Panel } from '../../../components/ui';
import { fetchJson, MobileHealth } from '../../../lib/api';
import {
  AutoDismissSeconds,
  CameraFacing,
  PhotoQuality,
  useDeviceSettings,
} from '../../../settings/SettingsProvider';

function ChoiceRow<T extends string | number>({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: T;
  options: Array<{ value: T; label: string }>;
  onChange: (value: T) => void;
}) {
  return (
    <View style={styles.choiceBlock}>
      <Text style={styles.choiceLabel}>{label}</Text>
      <View style={styles.choiceRow}>
        {options.map((option) => {
          const active = option.value === value;
          return (
            <Pressable
              key={String(option.value)}
              accessibilityRole="button"
              accessibilityState={{ selected: active }}
              onPress={() => onChange(option.value)}
              style={[styles.chip, active && styles.chipActive]}
            >
              <Text style={[styles.chipText, active && styles.chipTextActive]}>
                {option.label}
              </Text>
            </Pressable>
          );
        })}
      </View>
    </View>
  );
}

const FACING_OPTIONS: Array<{ value: CameraFacing; label: string }> = [
  { value: 'front', label: 'Front' },
  { value: 'back', label: 'Back' },
];

const QUALITY_OPTIONS: Array<{ value: PhotoQuality; label: string }> = [
  { value: 'small', label: 'Small' },
  { value: 'balanced', label: 'Balanced' },
  { value: 'high', label: 'High' },
];

const DISMISS_OPTIONS: Array<{ value: AutoDismissSeconds; label: string }> = [
  { value: 0, label: 'Off' },
  { value: 3, label: '3 s' },
  { value: 5, label: '5 s' },
  { value: 10, label: '10 s' },
];

export default function SettingsScreen() {
  const { serverUrl } = useAuth();
  const { settings, updateSettings } = useDeviceSettings();
  const insets = useSafeAreaInsets();
  const router = useRouter();
  const [checking, setChecking] = useState(false);
  const [health, setHealth] = useState<MobileHealth | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);
  const [resetMessage, setResetMessage] = useState<string | null>(null);
  const version = Constants.expoConfig?.version ?? '1.0.0';

  const testConnection = async () => {
    setChecking(true);
    setHealthError(null);
    setHealth(null);
    try {
      const result = await fetchJson<MobileHealth>(serverUrl, '/api/v1/mobile/health');
      setHealth(result);
    } catch (cause) {
      setHealthError(cause instanceof Error ? cause.message : 'Could not reach the host.');
    } finally {
      setChecking(false);
    }
  };

  const resetSettings = async () => {
    await updateSettings({
      cameraFacing: 'front',
      photoQuality: 'balanced',
      autoDismissSeconds: 0,
    });
    setResetMessage('Device settings are back to the defaults.');
  };

  return (
    <ScrollView style={styles.scroll} contentContainerStyle={[styles.content, { paddingTop: insets.top + 20 }]}>
      <Pressable accessibilityRole="button" onPress={() => router.back()} style={styles.back}>
        <Text style={styles.backText}>‹ More</Text>
      </Pressable>
      <Heading
        eyebrow="DEVICE SETTINGS"
        title="Settings"
        subtitle="Changes stay on this phone and apply to the Kiosk tab."
      />

      <Panel style={styles.panel}>
        <Text style={styles.sectionTitle}>Kiosk camera</Text>
        <ChoiceRow
          label="Camera side"
          value={settings.cameraFacing}
          options={FACING_OPTIONS}
          onChange={(value) => void updateSettings({ cameraFacing: value })}
        />
        <ChoiceRow
          label="Photo quality"
          value={settings.photoQuality}
          options={QUALITY_OPTIONS}
          onChange={(value) => void updateSettings({ photoQuality: value })}
        />
        <Text style={styles.hint}>
          Balanced (0.5) works for most phones. Use High (0.8) for dim rooms and Small (0.35) for slow Wi-Fi.
        </Text>
        <ChoiceRow
          label="Clear the result after"
          value={settings.autoDismissSeconds}
          options={DISMISS_OPTIONS}
          onChange={(value) => void updateSettings({ autoDismissSeconds: value })}
        />
        <Text style={styles.hint}>
          With a timer, the Kiosk tab returns to the camera by itself for the next person.
        </Text>
      </Panel>

      <Panel style={styles.panel}>
        <Text style={styles.sectionTitle}>Connection</Text>
        <View style={styles.detailRow}>
          <Text style={styles.detailLabel}>Server</Text>
          <Text style={styles.detailValue} numberOfLines={1}>
            {serverUrl.replace(/^https:\/\//, '')}
          </Text>
        </View>
        {healthError ? <Notice message={healthError} /> : null}
        {health ? (
          <Notice
            tone="info"
            message={`${health.server_name} is online · API ${health.api_version} · face engine ${
              health.recognition_ready ? 'ready' : 'not loaded yet'
            }`}
          />
        ) : null}
        <ActionButton
          title={checking ? 'Testing…' : 'Test connection'}
          variant="secondary"
          onPress={() => void testConnection()}
          disabled={checking}
        />
      </Panel>

      <Panel style={styles.panel}>
        <Text style={styles.sectionTitle}>About this app</Text>
        {resetMessage ? <Notice tone="info" message={resetMessage} /> : null}
        <Text style={styles.hint}>
          Face Attendance Mobile · version {version}. The host keeps all face data. This phone stores only your session token and these device settings in secure storage.
        </Text>
        <ActionButton
          title="Reset device settings"
          variant="secondary"
          onPress={() => void resetSettings()}
        />
      </Panel>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  scroll: { backgroundColor: colors.background, flex: 1 },
  content: { gap: 14, padding: 20, paddingBottom: 30 },
  back: { alignSelf: 'flex-start', paddingVertical: 4 },
  backText: { color: colors.accent, fontSize: 15, fontWeight: '700' },
  panel: { gap: 10 },
  sectionTitle: { color: colors.text, fontSize: 16, fontWeight: '800' },
  choiceBlock: { gap: 8 },
  choiceLabel: { color: colors.muted, fontSize: 11, fontWeight: '800', letterSpacing: 0.8, textTransform: 'uppercase' },
  choiceRow: { flexDirection: 'row', flexWrap: 'wrap', gap: 8 },
  chip: {
    backgroundColor: colors.surfaceRaised,
    borderColor: colors.border,
    borderRadius: 20,
    borderWidth: 1,
    paddingHorizontal: 16,
    paddingVertical: 9,
  },
  chipActive: { backgroundColor: '#153b37', borderColor: colors.accent },
  chipText: { color: colors.muted, fontSize: 13, fontWeight: '700' },
  chipTextActive: { color: colors.accent },
  hint: { color: colors.muted, fontSize: 11, lineHeight: 17 },
  detailRow: {
    borderBottomColor: colors.border,
    borderBottomWidth: 1,
    flexDirection: 'row',
    justifyContent: 'space-between',
    paddingVertical: 8,
  },
  detailLabel: { color: colors.muted, fontSize: 12 },
  detailValue: { color: colors.text, fontSize: 13, fontWeight: '700', maxWidth: '65%' },
});
