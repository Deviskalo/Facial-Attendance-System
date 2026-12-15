import { useCallback, useEffect, useState } from 'react';
import {
  ActivityIndicator,
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { useAuth } from '../../auth/AuthProvider';
import { ApiError, AttendanceRecord, Page } from '../../lib/api';
import { ActionButton, colors, Heading, Loading, Notice, Panel } from '../../components/ui';

const PAGE_SIZE = 50;
const EVENT_FILTERS = [
  { value: '', label: 'All events' },
  { value: 'CHECK_IN', label: 'Check-in' },
  { value: 'CHECK_OUT', label: 'Check-out' },
] as const;
const STATUS_FILTERS = [
  { value: '', label: 'Any status' },
  { value: 'ON_TIME', label: 'On time' },
  { value: 'LATE', label: 'Late' },
  { value: 'MANUAL', label: 'Manual' },
] as const;
const ROLE_FILTERS = [
  { value: '', label: 'Everyone' },
  { value: 'STUDENT', label: 'Students' },
  { value: 'TEACHER', label: 'Teachers' },
  { value: 'STAFF', label: 'Staff' },
  { value: 'EMPLOYEE', label: 'Employees' },
] as const;

function formatTimestamp(value: string): string {
  const parsed = new Date(value.replace(' ', 'T'));
  return Number.isNaN(parsed.getTime())
    ? value
    : parsed.toLocaleString(undefined, {
        month: 'short',
        day: 'numeric',
        hour: 'numeric',
        minute: '2-digit',
      });
}

export default function AttendanceScreen() {
  const { request } = useAuth();
  const insets = useSafeAreaInsets();
  const [records, setRecords] = useState<AttendanceRecord[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [eventType, setEventType] = useState('');
  const [status, setStatus] = useState('');
  const [role, setRole] = useState('');

  const load = useCallback(async (nextOffset = 0, refresh = false) => {
    if (refresh) setRefreshing(true);
    else if (nextOffset === 0) setLoading(true);
    else setLoadingMore(true);
    setError(null);
    const params = new URLSearchParams({
      limit: String(PAGE_SIZE),
      offset: String(nextOffset),
    });
    if (eventType) params.set('event_type', eventType);
    if (status) params.set('status', status);
    if (role) params.set('role', role);
    try {
      const page = await request<Page<AttendanceRecord>>(
        `/api/v1/mobile/attendance?${params.toString()}`,
      );
      setRecords((current) => nextOffset === 0 ? page.items : [...current, ...page.items]);
      setTotal(page.total);
      setOffset(nextOffset);
    } catch (cause) {
      setError(cause instanceof ApiError ? cause.message : 'Could not load attendance.');
    } finally {
      setLoading(false);
      setRefreshing(false);
      setLoadingMore(false);
    }
  }, [request, eventType, status, role]);

  const hasFilters = Boolean(eventType || status || role);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <ScrollView
      style={styles.scroll}
      contentContainerStyle={[styles.content, { paddingTop: insets.top + 20 }]}
      refreshControl={
        <RefreshControl refreshing={refreshing} onRefresh={() => void load(0, true)} tintColor={colors.accent} />
      }
    >
      <Heading eyebrow="ATTENDANCE LOG" title="Recent activity" subtitle={`${total} records · newest first`} />
      <Text style={styles.filterLabel}>EVENT</Text>
      <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.filters}>
        {EVENT_FILTERS.map((item) => (
          <Pressable
            key={item.label}
            onPress={() => setEventType(item.value)}
            style={[styles.filter, eventType === item.value && styles.filterActive]}
          >
            <Text style={[styles.filterText, eventType === item.value && styles.filterTextActive]}>
              {item.label}
            </Text>
          </Pressable>
        ))}
      </ScrollView>
      <Text style={styles.filterLabel}>STATUS</Text>
      <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.filters}>
        {STATUS_FILTERS.map((item) => (
          <Pressable
            key={item.label}
            onPress={() => setStatus(item.value)}
            style={[styles.filter, status === item.value && styles.filterActive]}
          >
            <Text style={[styles.filterText, status === item.value && styles.filterTextActive]}>
              {item.label}
            </Text>
          </Pressable>
        ))}
      </ScrollView>
      <Text style={styles.filterLabel}>ROLE</Text>
      <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.filters}>
        {ROLE_FILTERS.map((item) => (
          <Pressable
            key={item.label}
            onPress={() => setRole(item.value)}
            style={[styles.filter, role === item.value && styles.filterActive]}
          >
            <Text style={[styles.filterText, role === item.value && styles.filterTextActive]}>
              {item.label}
            </Text>
          </Pressable>
        ))}
      </ScrollView>
      {hasFilters ? (
        <Pressable
          accessibilityRole="button"
          onPress={() => {
            setEventType('');
            setStatus('');
            setRole('');
          }}
        >
          <Text style={styles.clearFilters}>Clear filters</Text>
        </Pressable>
      ) : null}
      {error ? <Notice message={error} /> : null}
      {loading && !records.length ? <Loading label="Loading attendance…" /> : null}
      {!loading && records.length === 0 ? (
        <Panel>
          <Text style={styles.empty}>
            {hasFilters
              ? 'No attendance records match these filters.'
              : 'No attendance records are available.'}
          </Text>
        </Panel>
      ) : null}
      {records.map((record) => {
        const checkIn = record.event_type === 'CHECK_IN';
        return (
          <Panel key={record.id} style={styles.record}>
            <View style={styles.recordTop}>
              <View style={[styles.eventMark, checkIn ? styles.markIn : styles.markOut]}>
                <Text style={[styles.eventMarkText, checkIn ? styles.textIn : styles.textOut]}>
                  {checkIn ? 'IN' : 'OUT'}
                </Text>
              </View>
              <View style={styles.recordIdentity}>
                <Text style={styles.name}>{record.name}</Text>
                <Text style={styles.secondary}>{record.employee_id} · {record.role.toLowerCase()}</Text>
              </View>
              <Text style={[styles.status, record.status === 'LATE' && styles.late, record.status === 'MANUAL' && styles.manual]}>
                {record.status === 'LATE' ? 'Late' : record.status === 'MANUAL' ? 'Manual' : 'On time'}
              </Text>
            </View>
            <Text style={styles.time}>{formatTimestamp(record.timestamp)} · {record.department}</Text>
          </Panel>
        );
      })}
      {records.length < total ? (
        <ActionButton
          title={loadingMore ? 'Loading…' : 'Load more'}
          onPress={() => void load(offset + PAGE_SIZE)}
          disabled={loadingMore}
          variant="secondary"
          trailing={loadingMore ? <ActivityIndicator color={colors.accent} /> : undefined}
        />
      ) : null}
      <Text style={styles.readOnly}>Attendance records are view-only in the mobile app.</Text>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  scroll: { backgroundColor: colors.background, flex: 1 },
  content: { gap: 12, padding: 20, paddingBottom: 30 },
  filterLabel: { color: colors.muted, fontSize: 10, fontWeight: '800', letterSpacing: 1, marginBottom: -6, marginTop: 2 },
  filters: { gap: 8, paddingVertical: 2 },
  filter: { backgroundColor: colors.surface, borderColor: colors.border, borderRadius: 20, borderWidth: 1, paddingHorizontal: 14, paddingVertical: 8 },
  filterActive: { backgroundColor: '#153b37', borderColor: colors.accent },
  filterText: { color: colors.muted, fontSize: 12, fontWeight: '700' },
  filterTextActive: { color: colors.accent },
  clearFilters: { color: colors.accent, fontSize: 12, fontWeight: '700', paddingVertical: 4 },
  record: { gap: 12 },
  recordTop: { alignItems: 'center', flexDirection: 'row', gap: 11 },
  eventMark: { alignItems: 'center', borderRadius: 9, height: 36, justifyContent: 'center', width: 40 },
  markIn: { backgroundColor: '#153b37' },
  markOut: { backgroundColor: '#263440' },
  eventMarkText: { fontSize: 10, fontWeight: '900' },
  textIn: { color: colors.accent },
  textOut: { color: '#b8c5e1' },
  recordIdentity: { flex: 1, gap: 4 },
  name: { color: colors.text, fontSize: 14, fontWeight: '700' },
  secondary: { color: colors.muted, fontSize: 11 },
  status: { color: colors.accent, fontSize: 11, fontWeight: '800' },
  late: { color: colors.warning },
  manual: { color: colors.muted },
  time: { borderTopColor: colors.border, borderTopWidth: 1, color: colors.muted, fontSize: 11, paddingTop: 10 },
  empty: { color: colors.muted, paddingVertical: 6 },
  readOnly: { color: '#71858a', fontSize: 11, lineHeight: 17, textAlign: 'center' },
});
