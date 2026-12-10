# Yenişəhər Xidmətləri Mərkəzi

FastAPI tətbiqi vətəndaş müraciətlərini qəbul edir, agentlərlə emal edir və nəticəni izləmə səhifəsində göstərir. Əməkdaş lövhəsi ayrıca giriş tələb edir.

## Render

Git repozitoriyasını Render-də Blueprint kimi seçin. [render.yaml](render.yaml) asılılıqların quraşdırılmasını, tətbiqin `$PORT` portunda bir proseslə başlamasını və `/muraciet` səhifəsinin yoxlanmasını müəyyən edir.

| Mühit dəyişəni | Dəyər |
| --- | --- |
| `OpenAI_API_KEY` | OpenAI açarı |
| `OpenAI_MODEL` | Layihənin istifadə edə bildiyi modelin adı |
| `STAFF_USERNAME` | Əməkdaş lövhəsi üçün istifadəçi adı |
| `STAFF_PASSWORD` | Əməkdaş lövhəsi üçün parol |

Dəyişənlərin adlarını cədvəldə göstərildiyi kimi daxil edin. Tətbiq ilk işəsalmada sıxılmış uydurma təlim bazasından işçi baza yaradır. Render-in pulsuz xidmətində müraciətlər, izləmə nömrələri və jurnallar xidmət yenidən başladıqda və ya yerləşdirildikdə itir. Bu yazıları saxlamaq üçün disk qoşulmuş Render xidmətində `YENISEHAR_DB_PATH=/var/data/yenisehar.db` təyin edin və diski `/var/data` ünvanına qoşun. [Render diskləri](https://render.com/docs/disks)

## Lokal işəsalma

```text
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 3032 --env-file .env
```

Lokal `.env` faylına cədvəldəki dəyişənləri əlavə edin. Uvicorn işəsalma zamanı onları prosesin mühitinə yükləyir. Formanın ünvanı [localhost:3032/muraciet](http://localhost:3032/muraciet)-dir.
