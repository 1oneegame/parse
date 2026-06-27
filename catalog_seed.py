from __future__ import annotations

SERVICE_CATALOG_SEED: list[dict[str, object]] = [
    {
        "name": "Общий анализ крови (ОАК)",
        "category": "laboratory",
        "synonyms": [
            "оак",
            "общий анализ крови",
            "клинический анализ крови",
            "cbc",
            "complete blood count",
        ],
    },
    {
        "name": "Общий анализ мочи (ОАМ)",
        "category": "laboratory",
        "synonyms": ["оам", "общий анализ мочи", "urinalysis", "анализ мочи общий"],
    },
    {
        "name": "Биохимический анализ крови",
        "category": "laboratory",
        "synonyms": ["биохимия крови", "биохимический анализ", "blood biochemistry"],
    },
    {
        "name": "Глюкоза крови",
        "category": "laboratory",
        "synonyms": ["глюкоза", "сахар крови", "blood glucose"],
    },
    {
        "name": "Гликированный гемоглобин",
        "category": "laboratory",
        "synonyms": [
            "hba1c",
            "гликозилированный гемоглобин",
            "гликированный гемоглобин",
        ],
    },
    {
        "name": "АЛТ",
        "category": "laboratory",
        "synonyms": ["alt", "аланинаминотрансфераза", "аланин аминотрансфераза"],
    },
    {
        "name": "АСТ",
        "category": "laboratory",
        "synonyms": ["ast", "аспартатаминотрансфераза", "аспартат аминотрансфераза"],
    },
    {
        "name": "Билирубин общий",
        "category": "laboratory",
        "synonyms": ["билирубин", "bilirubin total", "общий билирубин"],
    },
    {
        "name": "Креатинин",
        "category": "laboratory",
        "synonyms": ["creatinine", "креатинин кровь"],
    },
    {
        "name": "Мочевина",
        "category": "laboratory",
        "synonyms": ["urea", "мочевина кровь"],
    },
    {
        "name": "Холестерин общий",
        "category": "laboratory",
        "synonyms": ["cholesterol", "общий холестерин", "холестерин"],
    },
    {
        "name": "Триглицериды",
        "category": "laboratory",
        "synonyms": ["triglycerides", "тг", "триглицериды кровь"],
    },
    {
        "name": "Ферритин",
        "category": "laboratory",
        "synonyms": ["ferritin", "ферритин кровь"],
    },
    {
        "name": "Железо сывороточное",
        "category": "laboratory",
        "synonyms": ["сывороточное железо", "iron serum", "железо"],
    },
    {
        "name": "ТТГ",
        "category": "laboratory",
        "synonyms": ["tsh", "тиреотропный гормон", "ттг"],
    },
    {
        "name": "Свободный Т4",
        "category": "laboratory",
        "synonyms": ["free t4", "т4 свободный", "тироксин свободный"],
    },
    {
        "name": "Свободный Т3",
        "category": "laboratory",
        "synonyms": ["free t3", "т3 свободный", "трийодтиронин свободный"],
    },
    {
        "name": "Витамин D",
        "category": "laboratory",
        "synonyms": ["vitamin d", "25-oh vitamin d", "25-он витамин d"],
    },
    {
        "name": "Витамин B12",
        "category": "laboratory",
        "synonyms": ["vitamin b12", "цианокобаламин", "витамин б12"],
    },
    {
        "name": "Фолиевая кислота",
        "category": "laboratory",
        "synonyms": ["folic acid", "фолат", "витамин b9"],
    },
    {
        "name": "С-реактивный белок",
        "category": "laboratory",
        "synonyms": ["crp", "срб", "c-reactive protein"],
    },
    {
        "name": "Ревматоидный фактор",
        "category": "laboratory",
        "synonyms": ["rf", "ревмофактор", "rheumatoid factor"],
    },
    {
        "name": "Д-димер",
        "category": "laboratory",
        "synonyms": ["d-dimer", "д димер", "ддимер"],
    },
    {
        "name": "Коагулограмма",
        "category": "laboratory",
        "synonyms": ["гемостазиограмма", "coagulogram", "коагулограмма расширенная"],
    },
    {
        "name": "ПЦР на COVID-19",
        "category": "laboratory",
        "synonyms": ["пцр covid", "covid pcr", "пцр на коронавирус"],
    },
    {
        "name": "Антитела к COVID-19",
        "category": "laboratory",
        "synonyms": ["covid antibodies", "антитела covid", "антитела к коронавирусу"],
    },
    {
        "name": "Тест на ВИЧ",
        "category": "laboratory",
        "synonyms": ["hiv", "вич", "тест на hiv"],
    },
    {
        "name": "Гепатит B",
        "category": "laboratory",
        "synonyms": ["hbsag", "гепатит б", "hepatitis b"],
    },
    {
        "name": "Гепатит C",
        "category": "laboratory",
        "synonyms": ["anti-hcv", "гепатит с", "hepatitis c"],
    },
    {
        "name": "RW / сифилис",
        "category": "laboratory",
        "synonyms": ["rw", "сифилис", "реакция вассермана"],
    },
    {
        "name": "Группа крови и резус-фактор",
        "category": "laboratory",
        "synonyms": ["группа крови", "резус фактор", "blood group and rh"],
    },
    {
        "name": "Кальций общий",
        "category": "laboratory",
        "synonyms": ["calcium total", "кальций", "кальций общий"],
    },
    {
        "name": "Магний",
        "category": "laboratory",
        "synonyms": ["magnesium", "магний кровь"],
    },
    {
        "name": "Электролиты крови",
        "category": "laboratory",
        "synonyms": ["натрий калий хлор", "электролиты", "electrolytes"],
    },
    {
        "name": "Приём терапевта",
        "category": "doctor_visit",
        "synonyms": [
            "консультация терапевта",
            "терапевт первичный прием",
            "врач терапевт",
        ],
    },
    {
        "name": "Приём педиатра",
        "category": "doctor_visit",
        "synonyms": ["консультация педиатра", "педиатр первичный прием"],
    },
    {
        "name": "Приём гинеколога",
        "category": "doctor_visit",
        "synonyms": ["консультация гинеколога", "гинеколог прием", "осмотр гинеколога"],
    },
    {
        "name": "Приём уролога",
        "category": "doctor_visit",
        "synonyms": ["консультация уролога", "уролог прием"],
    },
    {
        "name": "Приём кардиолога",
        "category": "doctor_visit",
        "synonyms": ["консультация кардиолога", "кардиолог прием"],
    },
    {
        "name": "Приём эндокринолога",
        "category": "doctor_visit",
        "synonyms": ["консультация эндокринолога", "эндокринолог прием"],
    },
    {
        "name": "Приём невролога",
        "category": "doctor_visit",
        "synonyms": ["консультация невролога", "невропатолог прием", "невролог прием"],
    },
    {
        "name": "Приём офтальмолога",
        "category": "doctor_visit",
        "synonyms": ["консультация офтальмолога", "окулист прием"],
    },
    {
        "name": "Приём ЛОР-врача",
        "category": "doctor_visit",
        "synonyms": ["лор прием", "оториноларинголог консультация", "консультация лор"],
    },
    {
        "name": "Приём дерматолога",
        "category": "doctor_visit",
        "synonyms": ["консультация дерматолога", "дерматовенеролог прием"],
    },
    {
        "name": "УЗИ брюшной полости",
        "category": "diagnostics",
        "synonyms": ["узи обп", "ultrasound abdomen", "узи органов брюшной полости"],
    },
    {
        "name": "УЗИ малого таза",
        "category": "diagnostics",
        "synonyms": ["ultrasound pelvis", "узи органов малого таза"],
    },
    {
        "name": "УЗИ щитовидной железы",
        "category": "diagnostics",
        "synonyms": ["узи щитовидки", "thyroid ultrasound"],
    },
    {
        "name": "ЭКГ",
        "category": "diagnostics",
        "synonyms": ["electrocardiogram", "кардиограмма", "экг с расшифровкой"],
    },
    {
        "name": "ЭхоКГ",
        "category": "diagnostics",
        "synonyms": ["эхокардиография", "узи сердца", "echocardiography"],
    },
    {
        "name": "Рентген грудной клетки",
        "category": "diagnostics",
        "synonyms": ["рентген огк", "x-ray chest", "рентген легких"],
    },
    {
        "name": "Флюорография",
        "category": "diagnostics",
        "synonyms": [
            "fluorography",
            "флюроография",
            "флюорография органов грудной клетки",
        ],
    },
    {
        "name": "МРТ головного мозга",
        "category": "diagnostics",
        "synonyms": ["mri brain", "мрт мозга", "мрт головного мозга"],
    },
    {
        "name": "КТ грудной клетки",
        "category": "diagnostics",
        "synonyms": ["ct chest", "кт легких", "кт органов грудной клетки"],
    },
    {
        "name": "Внутривенная инъекция",
        "category": "procedure",
        "synonyms": ["в/в инъекция", "iv injection", "инъекция внутривенная"],
    },
    {
        "name": "Внутримышечная инъекция",
        "category": "procedure",
        "synonyms": [
            "в/м инъекция",
            "intramuscular injection",
            "инъекция внутримышечная",
        ],
    },
    {
        "name": "Капельница",
        "category": "procedure",
        "synonyms": ["инфузионная терапия", "внутривенная инфузия", "dropper"],
    },
    {
        "name": "Перевязка",
        "category": "procedure",
        "synonyms": ["смена повязки", "wound dressing", "перевязка раны"],
    },
    {
        "name": "Забор венозной крови",
        "category": "procedure",
        "synonyms": ["взятие крови из вены", "венепункция", "blood draw venous"],
    },
]
