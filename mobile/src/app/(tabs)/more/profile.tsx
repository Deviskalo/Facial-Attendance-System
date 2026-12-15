import { useRouter } from 'expo-router';
import { useState } from 'react';
import {
  KeyboardAvoidingView,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { useAuth } from '../../../auth/AuthProvider';
import { ActionButton, colors, Field, Heading, Notice, Panel } from '../../../components/ui';

export default function ProfileScreen() {
  const { user, serverUrl, updateProfile, changePassword, signOut } = useAuth();
  const router = useRouter();
  const insets = useSafeAreaInsets();

  const [displayName, setDisplayName] = useState(user?.display_name ?? '');
  const [savingName, setSavingName] = useState(false);
  const [nameMessage, setNameMessage] = useState<string | null>(null);
  const [nameError, setNameError] = useState<string | null>(null);

  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [savingPassword, setSavingPassword] = useState(false);
  const [passwordMessage, setPasswordMessage] = useState<string | null>(null);
  const [passwordError, setPasswordError] = useState<string | null>(null);

  const saveName = async () => {
    const trimmed = displayName.trim();
    if (!trimmed) {
      setNameError('Enter a display name.');
      setNameMessage(null);
      return;
    }
    if (trimmed === user?.display_name) {
      setNameMessage('Your display name is already up to date.');
      setNameError(null);
      return;
    }
    setSavingName(true);
    setNameError(null);
    setNameMessage(null);
    try {
      const updated = await updateProfile(trimmed);
      setDisplayName(updated.display_name);
      setNameMessage('Display name saved.');
    } catch (cause) {
      setNameError(cause instanceof Error ? cause.message : 'Could not save the display name.');
    } finally {
      setSavingName(false);
    }
  };

  const savePassword = async () => {
    setPasswordError(null);
    setPasswordMessage(null);
    if (!currentPassword) {
      setPasswordError('Enter your current password.');
      return;
    }
    if (newPassword.length < 12) {
      setPasswordError('The new password must have at least 12 characters.');
      return;
    }
    if (newPassword !== confirmPassword) {
      setPasswordError('The new passwords do not match.');
      return;
    }
    setSavingPassword(true);
    try {
      await changePassword(currentPassword, newPassword);
      setCurrentPassword('');
      setNewPassword('');
      setConfirmPassword('');
      setPasswordMessage('Password changed. Other signed-in devices were signed out.');
    } catch (cause) {
      setPasswordError(cause instanceof Error ? cause.message : 'Could not change the password.');
    } finally {
      setSavingPassword(false);
    }
  };

  return (
    <KeyboardAvoidingView
      behavior={Platform.OS === 'ios' ? 'padding' : undefined}
      style={styles.flex}
    >
      <ScrollView
        style={styles.scroll}
        contentContainerStyle={[styles.content, { paddingTop: insets.top + 20 }]}
        keyboardShouldPersistTaps="handled"
      >
        <Pressable
          accessibilityRole="button"
          onPress={() => router.back()}
          style={styles.back}
        >
          <Text style={styles.backText}>‹ More</Text>
        </Pressable>
        <Heading eyebrow="PROFILE" title="Your account" subtitle="Manage your name and password." />

        <Panel style={styles.panel}>
          <Text style={styles.sectionTitle}>Account details</Text>
          <View style={styles.detailRow}>
            <Text style={styles.detailLabel}>Username</Text>
            <Text style={styles.detailValue}>{user?.username}</Text>
          </View>
          <View style={styles.detailRow}>
            <Text style={styles.detailLabel}>Role</Text>
            <Text style={styles.detailValue}>{user?.role}</Text>
          </View>
          <View style={styles.detailRow}>
            <Text style={styles.detailLabel}>Server</Text>
            <Text style={styles.detailValue} numberOfLines={1}>
              {serverUrl.replace(/^https:\/\//, '')}
            </Text>
          </View>
        </Panel>

        <Panel style={styles.panel}>
          <Text style={styles.sectionTitle}>Display name</Text>
          {nameError ? <Notice message={nameError} /> : null}
          {nameMessage ? <Notice tone="info" message={nameMessage} /> : null}
          <Field
            label="Display name"
            value={displayName}
            onChangeText={setDisplayName}
            placeholder="Name shown on this account"
            maxLength={100}
          />
          <ActionButton
            title={savingName ? 'Saving…' : 'Save display name'}
            onPress={() => void saveName()}
            disabled={savingName}
          />
        </Panel>

        <Panel style={styles.panel}>
          <Text style={styles.sectionTitle}>Change password</Text>
          {passwordError ? <Notice message={passwordError} /> : null}
          {passwordMessage ? <Notice tone="info" message={passwordMessage} /> : null}
          <Field
            label="Current password"
            value={currentPassword}
            onChangeText={setCurrentPassword}
            placeholder="Your current password"
            secureTextEntry
            autoCapitalize="none"
          />
          <Field
            label="New password"
            value={newPassword}
            onChangeText={setNewPassword}
            placeholder="At least 12 characters"
            secureTextEntry
            autoCapitalize="none"
          />
          <Field
            label="Confirm new password"
            value={confirmPassword}
            onChangeText={setConfirmPassword}
            placeholder="Type the new password again"
            secureTextEntry
            autoCapitalize="none"
          />
          <Text style={styles.hint}>
            After a password change, other signed-in devices must sign in again. This phone keeps its session.
          </Text>
          <ActionButton
            title={savingPassword ? 'Changing…' : 'Change password'}
            onPress={() => void savePassword()}
            disabled={savingPassword}
          />
        </Panel>

        <ActionButton title="Sign out" variant="secondary" onPress={() => void signOut()} />
      </ScrollView>
    </KeyboardAvoidingView>
  );
}

const styles = StyleSheet.create({
  flex: { backgroundColor: colors.background, flex: 1 },
  scroll: { backgroundColor: colors.background, flex: 1 },
  content: { gap: 14, padding: 20, paddingBottom: 30 },
  back: { alignSelf: 'flex-start', paddingVertical: 4 },
  backText: { color: colors.accent, fontSize: 15, fontWeight: '700' },
  panel: { gap: 4 },
  sectionTitle: { color: colors.text, fontSize: 16, fontWeight: '800', marginBottom: 8 },
  detailRow: {
    borderBottomColor: colors.border,
    borderBottomWidth: 1,
    flexDirection: 'row',
    justifyContent: 'space-between',
    paddingVertical: 9,
  },
  detailLabel: { color: colors.muted, fontSize: 12 },
  detailValue: { color: colors.text, fontSize: 13, fontWeight: '700', maxWidth: '65%' },
  hint: { color: colors.muted, fontSize: 11, lineHeight: 17, marginBottom: 14 },
});
