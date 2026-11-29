# Корпоративный вход (SSO)

В окне входа появляется кнопка «Войти через …». Пользователь создаётся при первом входе, роль берётся из групп провайдера и обновляется при каждом входе (администратора, назначенного вручную, GebRPA не понижает). Логин/пароль, LDAP и токены продолжают работать.

## OpenID Connect

Keycloak, ADFS (2016+), Microsoft Entra ID, Яндекс 360 для бизнеса, Blitz Identity, Avanpost, Okta и другие.

1. У провайдера создайте клиента (confidential или public) с адресом возврата
   `https://rpa.company.ru/api/auth/oidc/callback` и добавьте группы в id_token (claim `groups` или `roles`).
2. Задайте переменные оркестратора:

```bash
RPA_PUBLIC_URL=https://rpa.company.ru
RPA_OIDC_ISSUER=https://sso.company.ru/realms/corp
RPA_OIDC_CLIENT_ID=gebrpa
RPA_OIDC_CLIENT_SECRET=…                    # для публичного клиента не нужен (PKCE)
RPA_OIDC_ROLE_CLAIM=groups                  # можно путь: realm_access.roles
RPA_OIDC_ROLES="RPA-Admins=admin;RPA-Dev=developer;RPA-Ops=operator;RPA-View=viewer"
RPA_OIDC_DEFAULT_ROLE=                      # пусто — без подходящей группы вход запрещён
RPA_OIDC_USERNAME_CLAIM=preferred_username  # запасные: email, sub
RPA_OIDC_NAME="Войти через корпоративную учётную запись"
```

Проверки: код авторизации с PKCE (S256), `state`, `nonce`, подпись id_token по ключам провайдера (RS256/384/512, PS256/384/512, ES256/384/512; `none` и HS* отклоняются), издатель, аудитория, срок. Если групп нет в id_token, они берутся из userinfo.

## SAML 2.0

ADFS, Shibboleth, Keycloak, Blitz и другие. Нужен пакет `python3-saml` (`pip install python3-saml`; на Linux — пакет `libxmlsec1`).

```bash
RPA_PUBLIC_URL=https://rpa.company.ru
RPA_SAML_IDP_METADATA=https://adfs.company.ru/FederationMetadata/2007-06/FederationMetadata.xml   # или путь к файлу
RPA_SAML_ROLE_ATTRIBUTE=http://schemas.xmlsoap.org/claims/Group
RPA_SAML_ROLES="RPA-Admins=admin;RPA-Ops=operator"
RPA_SAML_USERNAME_ATTRIBUTE=                # пусто — NameID
RPA_SAML_NAME="Войти через ADFS"
```

Метаданные GebRPA для провайдера: `https://rpa.company.ru/api/auth/saml/metadata` (ACS — `/api/auth/saml/acs`, HTTP-POST).

Проверки: подпись утверждения обязательна, ответ должен быть на выданный GebRPA запрос (`InResponseTo`), повторно использованное утверждение отклоняется, устаревшие алгоритмы подписи отклоняются. Номера запросов хранятся в памяти процесса: при нескольких экземплярах оркестратора включите «липкие» сессии на балансировщике.

## Группы Active Directory

Группы можно указывать коротким именем или полным DN: `CN=RPA-Admins,OU=Groups,DC=corp=admin` — роль пишется после последнего `=`. При совпадении нескольких групп выбирается самая сильная роль.

## Безопасность

- Токен сессии не передаётся в адресе: после входа браузер получает одноразовый код на 60 секунд и меняет его на токен.
- Успешные и неудачные входы пишутся в аудит (`auth.login`, `auth.failed` с причиной) и уходят в SIEM.
- Если пользователь с таким логином уже есть с локальным паролем, вход через SSO отклоняется: учётные записи не склеиваются молча.
