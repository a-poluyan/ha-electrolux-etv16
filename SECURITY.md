# Security / Безопасность

Use a trusted local network. Devices announce their ID and session key material over mDNS. Matching an ID prevents accidental selection of a different thermostat, but cannot prove who sent a network announcement. Keep untrusted clients off the thermostat network. Do not forward device UDP ports to the Internet.

Hommyn links and tokens grant control. Home Assistant stores the token for reconnection. Protect the configuration directory and its backups. The two public PNG routes contain no device state.

Report security problems privately to the maintainer through GitHub private vulnerability reporting when enabled. If unavailable, request a private contact channel without posting technical details or secrets. Never include a share link, token, QR code, device ID, backup or raw log.

Используйте доверенную локальную сеть. Сверка ID защищает от случайного выбора другого прибора. Само объявление mDNS не удостоверяет отправителя. Изолируйте недоверенные устройства и не открывайте UDP-порты терморегулятора в интернет.

Ссылка Hommyn и токен дают доступ к управлению. Токен хранится в данных записи Home Assistant. Ограничьте доступ к каталогу конфигурации и резервным копиям. Два общедоступных PNG содержат только изображения корпуса.

Сообщите о проблеме автору через закрытый канал GitHub, если он включён. Если канала нет, запросите способ приватной связи без технических подробностей. Не публикуйте ссылки Hommyn, токены, QR-коды, ID приборов, резервные копии и журналы.
