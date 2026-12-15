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
import { useAuth } from '../../../auth/AuthProvider';
import { ApiError, Page, Person } from '../../../lib/api';
import { ActionButton, colors, Heading, Loading, Notice, Panel } from '../../../components/ui';

const PAGE_SIZE = 100;

export default function MyClassesScreen() {
  const { request, user } = useAuth();
  const insets = useSafeAreaInsets();
  const [classes, setClasses] = useState<Array<{ id: number; name: string }>>([]);
  const [selectedClass, setSelectedClass] = useState<number | null>(null);
  const [students, setStudents] = useState<Person[]>([]);
  const [total, setTotal] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadingStudents, setLoadingStudents] = useState(false);
  const [refreshing, setRefreshing] = useState(false);

  const loadClasses = useCallback(async (refresh = false) => {
    if (refresh) setRefreshing(true);
    else setLoading(true);
    setError(null);
    try {
      const result = await request<{ items: Array<{ id: number; name: string }> }>(
        '/api/v1/mobile/me/classes',
      );
      setClasses(result.items);
      if (result.items.length && selectedClass === null) {
        setSelectedClass(result.items[0].id);
      }
    } catch (cause) {
      setError(cause instanceof ApiError ? cause.message : 'Could not load your classes.');
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [request, selectedClass]);

  const loadStudents = useCallback(async (classId: number) => {
    setLoadingStudents(true);
    setError(null);
    try {
      const page = await request<Page<Person>>(
        `/api/v1/mobile/people?role=STUDENT&class_id=${classId}&limit=${PAGE_SIZE}&offset=0`,
      );
      setStudents(page.items);
      setTotal(page.total);
    } catch (cause) {
      setError(cause instanceof ApiError ? cause.message : 'Could not load students.');
    } finally {
      setLoadingStudents(false);
    }
  }, [request]);

  useEffect(() => {
    void loadClasses();
  }, [loadClasses]);

  useEffect(() => {
    if (selectedClass !== null) {
      void loadStudents(selectedClass);
    } else {
      setStudents([]);
      setTotal(0);
    }
  }, [selectedClass, loadStudents]);

  if (loading && !classes.length) {
    return <Panel><Loading label="Loading your classes…" /></Panel>;
  }

  return (
    <ScrollView
      style={styles.scroll}
      contentContainerStyle={[styles.content, { paddingTop: insets.top + 20 }]}
      refreshControl={
        <RefreshControl refreshing={refreshing} onRefresh={() => void loadClasses(true)} tintColor={colors.accent} />
      }
    >
      <Heading
        eyebrow="MY CLASSES"
        title="Class attendance"
        subtitle={
          user?.linked_employee_id
            ? `${classes.length} classes linked to your account`
            : 'No person is linked to this mobile account yet.'
        }
      />
      {error ? <Notice message={error} /> : null}
      {!user?.linked_employee_id ? (
        <Panel>
          <Text style={styles.empty}>
            Ask an administrator to link this mobile account to your teacher or staff record.
          </Text>
        </Panel>
      ) : null}
      {classes.length > 0 ? (
        <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.filters}>
          {classes.map((item) => (
            <Pressable
              key={item.id}
              onPress={() => setSelectedClass(item.id)}
              style={[styles.filter, selectedClass === item.id && styles.filterActive]}
            >
              <Text style={[styles.filterText, selectedClass === item.id && styles.filterTextActive]}>
                {item.name}
              </Text>
            </Pressable>
          ))}
        </ScrollView>
      ) : null}
      {selectedClass !== null ? (
        <Panel style={styles.section}>
          <Text style={styles.sectionTitle}>
            {classes.find((item) => item.id === selectedClass)?.name ?? 'Class'} · {total} students
          </Text>
          {loadingStudents ? <Loading label="Loading students…" /> : null}
          {!loadingStudents && students.length === 0 ? (
            <Text style={styles.empty}>No students are assigned to this class.</Text>
          ) : null}
          {students.map((student) => (
            <View key={student.id} style={styles.studentRow}>
              <View style={styles.avatar}>
                <Text style={styles.avatarText}>
                  {student.name.trim().slice(0, 1).toUpperCase()}
                </Text>
              </View>
              <View style={styles.studentText}>
                <Text style={styles.name}>{student.name}</Text>
                <Text style={styles.secondary}>{student.id}</Text>
              </View>
            </View>
          ))}
        </Panel>
      ) : null}
      <Text style={styles.readOnly}>
        Class attendance records are read-only here. Use the Kiosk tab to mark attendance.
      </Text>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  scroll: { backgroundColor: colors.background, flex: 1 },
  content: { gap: 12, padding: 20, paddingBottom: 30 },
  filters: { gap: 8, paddingVertical: 2 },
  filter: { backgroundColor: colors.surface, borderColor: colors.border, borderRadius: 20, borderWidth: 1, paddingHorizontal: 14, paddingVertical: 9 },
  filterActive: { backgroundColor: '#153b37', borderColor: colors.accent },
  filterText: { color: colors.muted, fontSize: 12, fontWeight: '700' },
  filterTextActive: { color: colors.accent },
  section: { gap: 10 },
  sectionTitle: { color: colors.text, fontSize: 15, fontWeight: '800' },
  studentRow: { alignItems: 'center', flexDirection: 'row', gap: 11, paddingVertical: 6 },
  avatar: { alignItems: 'center', backgroundColor: '#193b3a', borderRadius: 18, height: 36, justifyContent: 'center', width: 36 },
  avatarText: { color: colors.accent, fontSize: 14, fontWeight: '800' },
  studentText: { flex: 1, gap: 2 },
  name: { color: colors.text, fontSize: 14, fontWeight: '700' },
  secondary: { color: colors.muted, fontSize: 11 },
  empty: { color: colors.muted, lineHeight: 20, paddingVertical: 6 },
  readOnly: { color: '#71858a', fontSize: 11, lineHeight: 17, textAlign: 'center' },
});
