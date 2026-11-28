# Семантическая таксономия базы знаний (Этап II — KB-002)

Таксономия построена по фактическому содержимому `softline_reference_export.json` (`445` страниц) и **не смешивается** с таксономией клиентских интентов `INTENT-002`.

Полная построчная классификация сохранена в `knowledge/page_classification.json`.

---

## Сводка по тематикам (`primary_topic`)

| Тематика (`primary_topic`) | Страниц | Основные подтемы и задачи | Пригодность для поддержки |
|---|---:|---|---|
| `delivery_and_payment_store` | 1 | Оплата заказа, электронная и физическая доставка, предзаказ, график работы, возврат/отмена | Высокая (`high`) |
| `personal_account_customer` | 37 | Вход в ЛК «Софтлайн Цифровой Актив», заказы, счета, ЭДО, документы, лицензии, подписки | Высокая (`high`) |
| `personal_account_corporate` | 4 | Корпоративный доступ к заказам, управление пользователями и ролями | Средняя (`medium`) |
| `softline_id_account` | 21 | Регистрация, вход, восстановление/смена пароля, профиль, удаление аккаунта, FAQ | Высокая (`high`) |
| `subscriptions_and_cloud` | 59 | Покупка, продление, переключение тарифов/триала, отмена подписок, Яндекс/Google/vCloud | Высокая (`high`) |
| `allsoft_marketplace_customer` | 39 | Покупка на Allsoft, оплата, доставка, возвраты, вопросы покупателей | Средняя (`medium`) |
| `checkout_and_payments_customer` | 85 | Сценарий оплаты, корзина, способы оплаты, статусы заказа, возвраты (включая справочные описания Checkout/Payments) | Средняя (`medium`) |
| `checkout_and_payments_technical` | 94 | API Checkout/Payments, вебхуки, iframe, аутентификация API | Низкая (`low`) |
| `checkout_and_payments_platform` | 11 | Обзор платформы Checkout/Payments | Низкая (`low`) |
| `softline_id_integration` | 16 | OAuth2 / OIDC интеграция для разработчиков | Низкая (`low`) |
| `merchant_and_vendor_portal` | 58 | Документация Merchant Portal и Softline Vendors (для продавцов/вендоров) | Низкая (`low`) |
| `allsoft_marketplace_partner` | 7 | Продажи, акции и скидки для партнёров Allsoft | Низкая (`low`) |
| `help_center_general` | 1 | Главная страница справочного центра (`docs.softline.com/ru-ru`) | Средняя (`medium`) |
| `portal_defective_or_empty` | 12 | 7 навигационных заглушек + 2 `undefined` + 3 `HTTP 404` | Непригодно (`none`) |
| **Итого** | **445** | | |
