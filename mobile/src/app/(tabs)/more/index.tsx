import Constants from 'expo-constants';
import { useRouter } from 'expo-router';
import { Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { useAuth } from '../../../auth/AuthProvider';
import { ActionButton, colors, Heading, Panel } from '../../../components/ui';

function MenuRow({
  title,
  detail,
  onPress,
}: {
  title: string;
  detail: string;
  onPress: () => void;
}) {
  return (
    <Pressable
      accessibilityRole="button"
      onPress={onPress}
      style={({ pressed }) => [styles.row, pressed && styles.rowPressed]}
    >
      <View style={styles.rowText}>
        <Text style={styles.rowTitle}>{title}</Text>
        <Text style={styles.rowDetail}>{detail}</Text>
      </View>
      <Text style={styles.chevron}>›</Text>
    </Pressable>
  );
}

export default function MoreScreen() {
  const { user, serverUrl, signOut } = useAuth();
  const insets = useSafeAreaInsets();
  const router = useRouter();
  const isAdmin = user?.role === 'admin';
  const version = Constants.expoConfig?.version ?? '1.0.0';

  return (
    <ScrollView style={styles.scroll} contentContainerStyle={[styles.content, { paddingTop: insets.top + 20 }]}>
      <Heading eyebrow="ACCOUNT AND DEVICE" title="More" subtitle="Profile, settings and help." />

      <Panel style={styles.accountCard}>
        <View style={styles.avatar}>
          <Text style={styles.avatarText}>
            {(user?.display_name || user?.username || '?').trim().slice(0, 1).toUpperCase()}
          </Text>
        </View>
        <View style={styles.accountText}>
          <Text style={styles.accountName}>{user?.display_name}</Text>
          <Text style={styles.accountMeta}>@{user?.username}</Text>
        </View>
        <Text style={styles.roleBadge}>{user?.role}</Text>
      </Panel>

      <Panel style={styles.menu}>
        <MenuRow
          title="Profile"
          detail="Edit your display name and change your password."
          onPress={() => router.push('/more/profile')}
        />
        <View style={styles.divider} />
        <MenuRow
          title="Settings"
          detail="Camera, photo quality, result timer and connection test."
          onPress={() => router.push('/more/settings')}
        />
        <View style={styles.divider} />
        <MenuRow
          title="My classes"
          detail="View the classes and students linked to your account."
          onPress={() => router.push('/more/classes')}
        />
      </Panel>

      <Panel style={styles.info}>
        <Text style={styles.infoTitle}>Kiosk permissions</Text>
        <Text style={styles.infoText}>
          {isAdmin || user?.role === 'operator'
            ? 'Your account can mark attendance from the Kiosk tab.'
            : 'Your account can view attendance only. Reviewer accounts cannot mark attendance.'}
        </Text>
        <Text style={styles.infoText}>
          {isAdmin
            ? 'As an admin you can also add people from the host admin panel.'
            : 'Ask an administrator to change your role or reset your password.'}
        </Text>
      </Panel>

      <Panel style={styles.info}>
        <Text style={styles.infoTitle}>About</Text>
        <Text style={styles.infoText}>Face Attendance Mobile · version {version}</Text>
        <Text style={styles.infoText}>
          Connected host: {serverUrl.replace(/^https:\/\//, '')}
        </Text>
        <Text style={styles.infoText}>
          Photos go to your school host for face matching. The app keeps no face image on the phone.
        </Text>
      </Panel>

      <ActionButton title="Sign out" variant="secondary" onPress={() => void signOut()} />
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  scroll: { backgroundColor: colors.background, flex: 1 },
  content: { gap: 14, padding: 20, paddingBottom: 30 },
  accountCard: { alignItems: 'center', flexDirection: 'row', gap: 13 },
  avatar: {
    alignItems: 'center',
    backgroundColor: '#193b3a',
    borderRadius: 26,
    height: 52,
    justifyContent: 'center',
    width: 52,
  },
  avatarText: { color: colors.accent, fontSize: 20, fontWeight: '800' },
  accountText: { flex: 1, gap: 4 },
  accountName: { color: colors.text, fontSize: 17, fontWeight: '800' },
  accountMeta: { color: colors.muted, fontSize: 12 },
  roleBadge: {
    backgroundColor: '#153b37',
    borderRadius: 20,
    color: colors.accent,
    fontSize: 10,
    fontWeight: '800',
    overflow: 'hidden',
    paddingHorizontal: 10,
    paddingVertical: 5,
    textTransform: 'uppercase',
  },
  menu: { gap: 4, paddingVertical: 6 },
  row: {
    alignItems: 'center',
    borderRadius: 12,
    flexDirection: 'row',
    gap: 12,
    paddingHorizontal: 10,
    paddingVertical: 12,
  },
  rowPressed: { backgroundColor: colors.surfaceRaised },
  rowText: { flex: 1, gap: 4 },
  rowTitle: { color: colors.text, fontSize: 15, fontWeight: '700' },
  rowDetail: { color: colors.muted, fontSize: 12, lineHeight: 17 },
  chevron: { color: colors.accent, fontSize: 24, fontWeight: '300' },
  divider: { backgroundColor: colors.border, height: 1, marginHorizontal: 10 },
  info: { gap: 8 },
  infoTitle: { color: colors.text, fontSize: 14, fontWeight: '800' },
  infoText: { color: colors.muted, fontSize: 12, lineHeight: 18 },
});
