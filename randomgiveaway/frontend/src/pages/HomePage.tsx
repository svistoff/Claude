import { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  ApiError,
  createGiveaway,
  importParticipants,
  listGiveaways,
  listInstagramConnectedAccounts,
  loadCommentsLive,
  publishTelegram,
} from '../api/client'
import {
  defaultSettings,
  type Giveaway,
  type GiveawaySettings,
  type InstagramConnectedAccount,
  type Source,
} from '../api/types'
import { AdminTokenField } from '../components/AdminTokenField'
import { Switch } from '../components/Switch'
import { SOURCES, sourceLabel } from '../lib/sources'

function formatDate(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  return d.toLocaleString('ru-RU', {
    day: '2-digit',
    month: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  })
}

export function HomePage() {
  const navigate = useNavigate()

  const [source, setSource] = useState<Source>('instagram')
  const [postUrl, setPostUrl] = useState('')
  const [telegramText, setTelegramText] = useState('')
  const [telegramImage, setTelegramImage] = useState<File | null>(null)
  const [title, setTitle] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [importFormat, setImportFormat] = useState<'csv' | 'json' | 'list'>('csv')
  const [settings, setSettings] = useState<GiveawaySettings>(defaultSettings)
  const [excludedUsersText, setExcludedUsersText] = useState('')

  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const [running, setRunning] = useState<Giveaway[] | null>(null)
  const [connectedAccounts, setConnectedAccounts] = useState<InstagramConnectedAccount[]>([])
  const [connectLinkCopied, setConnectLinkCopied] = useState(false)

  function updateSettings<K extends keyof GiveawaySettings>(key: K, value: GiveawaySettings[K]) {
    setSettings((s) => ({ ...s, [key]: value }))
  }

  function toggleTagAccount(accountId: number) {
    setSettings((s) => {
      const has = s.instagram_tag_account_ids.includes(accountId)
      return {
        ...s,
        instagram_tag_account_ids: has
          ? s.instagram_tag_account_ids.filter((id) => id !== accountId)
          : [...s.instagram_tag_account_ids, accountId],
      }
    })
  }

  async function handleCopyConnectLink() {
    const link = `${window.location.origin}/api/instagram/connect/start`
    try {
      await navigator.clipboard.writeText(link)
      setConnectLinkCopied(true)
      window.setTimeout(() => setConnectLinkCopied(false), 2000)
    } catch {
      window.prompt('Скопируйте ссылку и отправьте партнёру:', link)
    }
  }

  // «Идущие розыгрыши» — список с сервера, а не состояние этой вкладки:
  // запущенный розыгрыш можно открыть заново после закрытия страницы или
  // с другого устройства.
  const refreshRunning = useCallback(() => {
    listGiveaways('running')
      .then(setRunning)
      .catch(() => setRunning([]))
  }, [])

  useEffect(() => {
    refreshRunning()
  }, [refreshRunning])

  useEffect(() => {
    if (source !== 'instagram_tags') return
    listInstagramConnectedAccounts()
      .then(setConnectedAccounts)
      .catch(() => {})
  }, [source])

  async function handleLoadComments() {
    setError(null)

    if (source === 'import') {
      if (!file) {
        setError('Выберите файл для импорта')
        return
      }
    } else if (source === 'telegram') {
      if (!telegramText.trim()) {
        setError('Введите текст поста')
        return
      }
    } else if (source === 'instagram_tags') {
      if (settings.instagram_tag_account_ids.length === 0) {
        setError('Выберите хотя бы один подключённый аккаунт, отметку которого нужно проверять')
        return
      }
    } else if (!postUrl.trim()) {
      setError('Укажите ссылку на пост')
      return
    }

    setLoading(true)
    try {
      const finalSettings: GiveawaySettings = {
        ...settings,
        excluded_users: excludedUsersText
          .split('\n')
          .map((s) => s.trim())
          .filter(Boolean),
      }

      const giveaway = await createGiveaway({
        source,
        post_url: source === 'import' ? postUrl.trim() || `import:${file!.name}` : postUrl.trim(),
        title: title.trim() || null,
        settings: finalSettings,
      })

      if (source === 'telegram') {
        await publishTelegram(giveaway.id, telegramText.trim(), telegramImage)
        refreshRunning()
        navigate(`/giveaway/${giveaway.id}`)
        return
      }

      const result =
        source === 'import'
          ? await importParticipants(giveaway.id, file!, importFormat)
          : await loadCommentsLive(giveaway.id)

      refreshRunning()
      // Дальше всё живёт на отдельном экране, привязанном к id на сервере:
      // счётчик участников + «ПРОВЕСТИ РОЗЫГРЫШ».
      navigate(`/giveaway/${giveaway.id}`, { state: { preview: result } })
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Не удалось загрузить комментарии. Проверьте соединение.')
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="page">
      <div className="page-inner">
        <div className="brand">Random.ЕКБ ГИД</div>

        <h1 className="title">Розыгрыш</h1>
        <p className="subtitle">Выберите площадку и вставьте ссылку на пост.</p>

        <section className="running-block">
          <div className="running-head">
            <h2 className="running-title">Идущие розыгрыши</h2>
            <button
              type="button"
              className="btn btn-ghost"
              style={{ width: 'auto', padding: '4px 0', fontSize: '0.85rem' }}
              onClick={refreshRunning}
            >
              Обновить
            </button>
          </div>

          {running === null ? (
            <p className="field-hint">Загружаем список…</p>
          ) : running.length === 0 ? (
            <p className="field-hint">
              Пока пусто. Запустите розыгрыш ниже — он появится здесь и его можно будет открыть
              в любой момент, даже после закрытия вкладки.
            </p>
          ) : (
            <div className="running-list">
              {running.map((g) => (
                <div className="running-row" key={g.id}>
                  <div className="running-row-main">
                    <div className="running-row-title">{g.title || 'Без названия'}</div>
                    <div className="running-row-meta">
                      {sourceLabel(g.source)} · {g.participants_count} участн. ·{' '}
                      {formatDate(g.created_at)}
                    </div>
                  </div>
                  <button
                    type="button"
                    className="btn btn-secondary running-open-btn"
                    onClick={() => navigate(`/giveaway/${g.id}`)}
                  >
                    Открыть
                  </button>
                </div>
              ))}
            </div>
          )}
        </section>

        <AdminTokenField />

        {error && <div className="error-box">{error}</div>}

        <div className="source-grid">
          {SOURCES.map((s) => (
            <button
              key={s.value}
              type="button"
              className="source-btn"
              data-active={source === s.value}
              onClick={() => setSource(s.value)}
            >
              {s.label}
            </button>
          ))}
        </div>

        <div className="card">
          {source === 'import' ? (
            <>
              <div className="field">
                <label htmlFor="file">Файл участников (CSV / JSON / список usernames)</label>
                <input
                  id="file"
                  type="file"
                  accept=".csv,.json,.txt"
                  onChange={(e) => setFile(e.target.files?.[0] ?? null)}
                />
              </div>
              <div className="field">
                <label htmlFor="format">Формат файла</label>
                <select
                  id="format"
                  value={importFormat}
                  onChange={(e) => setImportFormat(e.target.value as typeof importFormat)}
                  style={{
                    width: '100%',
                    padding: '14px 16px',
                    borderRadius: 10,
                    border: '1px solid var(--border)',
                    background: 'var(--bg-elevated)',
                    color: 'var(--text)',
                    fontSize: '1rem',
                  }}
                >
                  <option value="csv">CSV</option>
                  <option value="json">JSON</option>
                  <option value="list">Список usernames (по одному в строке)</option>
                </select>
              </div>
            </>
          ) : source === 'telegram' ? (
            <>
              <div className="field">
                <label htmlFor="telegram-text">Текст поста для канала</label>
                <textarea
                  id="telegram-text"
                  rows={5}
                  value={telegramText}
                  onChange={(e) => setTelegramText(e.target.value)}
                  placeholder={'Например: Разыгрываем билеты на фестиваль!\nЖми «Участвую» и приглашай друзей — больше шансов на победу.'}
                />
                <p className="field-hint">
                  Бот сам опубликует этот текст в канал с кнопкой «Участвую» — ссылку на пост вставлять не нужно.
                </p>
              </div>
              <div className="field">
                <label htmlFor="telegram-image">Картинка к посту (необязательно)</label>
                <input
                  id="telegram-image"
                  type="file"
                  accept="image/*"
                  onChange={(e) => setTelegramImage(e.target.files?.[0] ?? null)}
                />
                {telegramImage && (
                  <p className="field-hint">
                    {telegramImage.name} — с картинкой текст поста ограничен 1024 символами (подпись к фото).
                  </p>
                )}
              </div>
            </>
          ) : source === 'instagram_tags' ? (
            <div className="field">
              <label>Какие аккаунты обязательно должны быть отмечены на фото</label>
              {connectedAccounts.length === 0 ? (
                <p className="field-hint">
                  Пока нет ни одного подключённого аккаунта — отправьте ссылку ниже себе или партнёру,
                  чтобы он разово разрешил нам видеть, кто его отметил.
                </p>
              ) : (
                <div className="card" style={{ padding: '8px 16px', marginBottom: 0 }}>
                  {connectedAccounts.map((acc) => (
                    <Switch
                      key={acc.id}
                      label={`@${acc.username ?? acc.id}`}
                      checked={settings.instagram_tag_account_ids.includes(acc.id)}
                      onChange={() => toggleTagAccount(acc.id)}
                    />
                  ))}
                </div>
              )}
              <button
                type="button"
                className="btn btn-ghost"
                style={{ width: 'auto', padding: '6px 0', marginTop: 12 }}
                onClick={handleCopyConnectLink}
              >
                {connectLinkCopied ? 'Ссылка скопирована ✓' : '🔗 Скопировать ссылку для подключения аккаунта'}
              </button>
            </div>
          ) : (
            <div className="field">
              <label htmlFor="post-url">Ссылка на пост</label>
              <input
                id="post-url"
                type="url"
                value={postUrl}
                onChange={(e) => setPostUrl(e.target.value)}
                placeholder="https://www.instagram.com/p/..."
              />
            </div>
          )}

          <div className="field">
            <label htmlFor="title">Название розыгрыша (необязательно)</label>
            <input
              id="title"
              type="text"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="Например: Билеты на фестиваль"
            />
          </div>
        </div>

        <div className="card">
          <div className="field" style={{ marginBottom: 8 }}>
            <label htmlFor="winners">Количество победителей</label>
            <input
              id="winners"
              type="number"
              min={1}
              value={settings.winners_count}
              onChange={(e) => updateSettings('winners_count', Math.max(1, Number(e.target.value)))}
            />
          </div>
          <div className="field">
            <label htmlFor="backups">Количество запасных</label>
            <input
              id="backups"
              type="number"
              min={0}
              value={settings.backup_winners_count}
              onChange={(e) => updateSettings('backup_winners_count', Math.max(0, Number(e.target.value)))}
            />
          </div>

          <Switch
            label="Один пользователь = один шанс"
            hint={
              source === 'telegram'
                ? 'Иначе за каждого приглашённого друга — дополнительный шанс'
                : source === 'instagram_tags'
                  ? 'Иначе несколько подходящих постов одного человека увеличивают его шанс'
                  : 'Иначе несколько комментариев одного человека увеличивают его шанс'
            }
            checked={settings.unique_user}
            onChange={(v) => updateSettings('unique_user', v)}
          />
          {source !== 'telegram' && source !== 'instagram_tags' && (
            <>
              <Switch
                label="Учитывать ответы на комментарии"
                checked={settings.include_replies}
                onChange={(v) => updateSettings('include_replies', v)}
              />
              <Switch
                label="Требовать упоминание пользователя (@)"
                checked={settings.require_mention}
                onChange={(v) => updateSettings('require_mention', v)}
              />
            </>
          )}
          <Switch
            label="Исключить автора поста"
            checked={settings.exclude_post_author}
            onChange={(v) => updateSettings('exclude_post_author', v)}
          />

          {source !== 'telegram' && source !== 'instagram_tags' && (
            <div className="field" style={{ marginTop: 16 }}>
              <label htmlFor="required-text">Учитывать только комментарии, содержащие (необязательно)</label>
              <input
                id="required-text"
                type="text"
                value={settings.required_text ?? ''}
                onChange={(e) => updateSettings('required_text', e.target.value || null)}
                placeholder="например: @друг"
              />
            </div>
          )}

          <div className="field">
            <label htmlFor="excluded">Исключить пользователей (по одному в строке)</label>
            <textarea
              id="excluded"
              rows={3}
              value={excludedUsersText}
              onChange={(e) => setExcludedUsersText(e.target.value)}
              placeholder={'@user1\n@user2'}
            />
          </div>
        </div>

        <button className="btn btn-primary" onClick={handleLoadComments} disabled={loading}>
          {loading
            ? source === 'telegram'
              ? 'Публикуем…'
              : 'Загружаем…'
            : source === 'telegram'
              ? 'Опубликовать в Telegram'
              : source === 'instagram_tags'
                ? 'Найти отметки'
                : 'Загрузить комментарии'}
        </button>
      </div>
    </div>
  )
}
