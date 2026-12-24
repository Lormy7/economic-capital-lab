# Сторонние компоненты и источники

- Rust: chrono, serde, serde_json и их зависимости. Версии зафиксированы в `calculator/Cargo.lock`; доступные файлы лицензий включены в `docs/licenses/rust/`.
- Python: numpy, pandas, CatBoost, openpyxl, truststore; локальная интерпретация — llama-cpp-python. Версии указаны в requirements. Лицензии установленных пакетов находятся в их dist-info в окружении Python.
- Qwen2.5 0.5B Instruct GGUF: https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF. Apache License 2.0. Весовой файл не включён в архив исходников.
- Figtree: встроенный шрифт, SIL Open Font License; `web/OFL.txt`.
- Рыночные наблюдения: https://www.cbr.ru/hd_base/zcyc_params/; каждый объект содержит точную ссылку запроса, дату и время получения. Прямой адаптер MOEX использует https://iss.moex.com/iss/.
- Учебные входные и контрольные CSV предоставлены пользователем для проекта. Выходной CSV не применяется как источник ответов калькулятора.
