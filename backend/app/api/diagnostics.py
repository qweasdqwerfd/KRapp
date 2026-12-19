from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import selectinload
from datetime import datetime
import random

from app.core.database import get_db
from app.api.deps import get_current_user, require_roles
from app.models.entities import (
    User, EquipmentItem, EquipmentModel, DiagnosticLog,
    MaintenanceOrder, MalfunctionPattern, ModelMalfunction
)
from app.schemas.schemas import BarcodeScanRequest, DiagnosticResultOut, MalfunctionPatternOut

router = APIRouter(prefix="/diagnostics", tags=["Мобильная диагностика и сканирование штрихкодов"])

@router.post("/scan", response_model=DiagnosticResultOut)
async def scan_barcode_diagnostic(
    req: BarcodeScanRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_roles(["ADMIN", "TECHNICIAN"]))
):
    """
    Основной эндпоинт мобильного сканирования штрихкода (Android клиент).
    1. Находит оборудование по штрихкоду (или парсит внешний штрихкод).
    2. Извлекает характеристики и список типичных поломок модели (база DNS).
    3. Создает запись журнала диагностики и при необходимости заказ на ремонт.
    """
    stmt = (
        select(EquipmentItem)
        .options(
            selectinload(EquipmentItem.model).selectinload(EquipmentModel.manufacturer),
            selectinload(EquipmentItem.model).selectinload(EquipmentModel.category),
            selectinload(EquipmentItem.model).selectinload(EquipmentModel.specifications)
        )
        .where(EquipmentItem.barcode == req.barcode)
    )

    # Ищем оборудование по штрихкоду.
    # Учитываем, что EAN-13 с ведущим нулём может быть
    # распознан сканером как 12-значный UPC-A.

    barcode_value = req.barcode.strip()

    equipment_stmt = (
        select(EquipmentItem)
        .options(
            selectinload(EquipmentItem.model).selectinload(EquipmentModel.manufacturer),
            selectinload(EquipmentItem.model).selectinload(EquipmentModel.category),
            selectinload(EquipmentItem.model).selectinload(EquipmentModel.specifications)
        )
    )

    # 1. Сначала ищем точное совпадение.
    res = await db.execute(
        equipment_stmt.where(EquipmentItem.barcode == barcode_value)
    )
    item = res.scalars().first()

    # 2. Если не найдено, проверяем UPC-A:
    # 12 цифр дополняем ведущим нулём и повторяем поиск.
    if (
        item is None
        and len(barcode_value) == 12
        and barcode_value.isdigit()
    ):
        normalized_barcode = "0" + barcode_value

        res = await db.execute(
            equipment_stmt.where(
                EquipmentItem.barcode == normalized_barcode
            )
        )
        item = res.scalars().first()

    if not item:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"Оборудование со штрихкодом {barcode_value} "
                "не найдено в локальной БД. "
                "Выполните предварительный импорт через DNS-парсер."
            )
        )


    if not item:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Оборудование со штрихкодом {req.barcode} не найдено в локальной БД. Выполните предварительный импорт через DNS-парсер."
        )


    # Загружаем типовые неисправности модели
    malfunc_stmt = (
        select(MalfunctionPattern, ModelMalfunction.occurrence_frequency_pct)
        .join(ModelMalfunction, ModelMalfunction.malfunction_id == MalfunctionPattern.id)
        .where(ModelMalfunction.model_id == item.model_id)
    )
    mf_res = await db.execute(malfunc_stmt)
    malfunctions_with_freq = mf_res.all()

    # Отдельно формируем список потенциальных неисправностей модели.
    # Их наличие в базе НЕ означает, что поломка обнаружена.
    matched_list = [
        MalfunctionPatternOut(
            id=mf.id,
            code=mf.code,
            title=mf.title,
            symptom_description=mf.symptom_description,
            possible_root_cause=mf.possible_root_cause,
            criticality_level=mf.criticality_level,
            recommended_remedy=mf.recommended_remedy,
            occurrence_frequency_pct=freq
        )
        for mf, freq in malfunctions_with_freq
    ]

    # Ключевые фразы для сопоставления введённых симптомов.
    symptom_keywords = {
        "ERR-THRM-01": [
            "перегрев", "перегревается", "греется",
            "горячий", "шум вентилятора", "вентилятор шумит",
            "троттлинг", "снижение частоты"
        ],
        "ERR-PWR-02": [
            "не включается", "не запускается",
            "не реагирует на кнопку", "нет питания",
            "не заряжается", "короткое замыкание"
        ],
        "ERR-DISP-03": [
            "артефакты", "мерцание", "мерцает",
            "полосы", "изображение пропадает", "экран мигает"
        ],
        "ERR-MON-IMG-01": [
            "нет изображения", "черный экран",
            "экран черный", "нет сигнала",
            "изображение пропадает"
        ],
        "ERR-MON-FLCK-02": [
            "мерцание", "мерцает", "полосы",
            "артефакты", "мигает экран"
        ],
        "ERR-GAS-IGN-01": [
            "нет искры", "не поджигается",
            "не зажигается", "нет розжига",
            "не работает электроподжиг"
        ],
        "ERR-GAS-FLAME-02": [
            "пламя гаснет", "не держит пламя",
            "гаснет конфорка", "неустойчивое пламя",
            "запах газа", "утечка газа"
        ],
        "ERR-GRD-MOTOR-01": [
            "не включается", "не запускается",
            "мотор гудит", "двигатель гудит",
            "нож не вращается", "заклинило"
        ],
        "ERR-GRD-GRIND-02": [
            "неравномерный помол", "плохо мелет",
            "скрежет", "посторонний шум",
            "сильная вибрация"
        ]
    }

    symptom_text = (req.observed_symptoms or "").strip().lower()

    # Обычное сканирование штрихкода не считается описанием поломки.
    generic_phrases = [
        "сканирование с мобильного терминала",
        "плановое сканирование"
    ]

    has_actual_symptoms = (
        bool(symptom_text)
        and not any(phrase in symptom_text for phrase in generic_phrases)
    )

    # Ищем совпадения только среди неисправностей конкретной модели.
    matched_pairs = []

    if has_actual_symptoms:
        for mf, freq in malfunctions_with_freq:
            keywords = symptom_keywords.get(mf.code, [])

            if any(keyword in symptom_text for keyword in keywords):
                matched_pairs.append((mf, freq))

    # Выбираем наиболее критичную совпавшую неисправность.
    top_critical_malfunc = next(
        (
            mf for mf, freq in matched_pairs
            if mf.criticality_level in ["HIGH", "CRITICAL"]
        ),
        None
    )

    # Формируем рекомендацию только при реальном совпадении симптомов.
    action = "NO_ACTION"

    if top_critical_malfunc:
        action = "URGENT_REPAIR"
        conclusion = (
            f"По введённым симптомам обнаружено совпадение "
            f"с критичной типовой неисправностью: "
            f"{top_critical_malfunc.title}. "
            f"Рекомендовано: {top_critical_malfunc.recommended_remedy}"
        )

    elif matched_pairs:
        action = "PREVENTIVE_MAINTENANCE"
        first_match = matched_pairs[0][0]
        conclusion = (
            f"По введённым симптомам обнаружено совпадение "
            f"с типовой неисправностью: {first_match.title}. "
            f"Рекомендована проверка и обслуживание. "
            f"{first_match.recommended_remedy}"
        )

    elif has_actual_symptoms:
        conclusion = (
            "По введённым симптомам не найдено совпадений "
            "с шаблонами базы знаний. Это не подтверждает "
            "полную исправность оборудования: требуется "
            "дополнительная проверка."
        )

    else:
        conclusion = (
            "Штрихкод успешно считан. Симптомы неисправности "
            "не указаны, поэтому фактическая диагностика "
            "не выполнялась. Ниже приведены типовые "
            "неисправности данной модели."
        )


    # Сохраняем в журнал диагностики (DiagnosticLog)
    diag_log = DiagnosticLog(
        equipment_id=item.id,
        diagnostician_id=current_user.id,
        department_id=req.department_id,
        scanned_barcode=req.barcode,
        scan_timestamp=datetime.utcnow(),
        dns_source_url=req.external_marketplace_url or f"https://dns-shop.ru/product/{item.model.vendor_code.lower()}",
        observed_symptoms=req.observed_symptoms or "Плановое сканирование штрихкода мобильным терминалом",
        matched_malfunction_id=(top_critical_malfunc.id if top_critical_malfunc else (matched_pairs[0][0].id if matched_pairs else None)),
        diagnostic_conclusion=conclusion,
        recommended_action=action
    )
    db.add(diag_log)
    await db.flush()

    # Если требуется ремонт, автоматически создаем заказ на ремонт
    order_num = None
    if action in ["URGENT_REPAIR", "PREVENTIVE_MAINTENANCE"]:
        order_num = f"ORD-AUTO-{datetime.utcnow().strftime('%y%m%d')}-{random.randint(1000, 9999)}"
        new_order = MaintenanceOrder(
            equipment_id=item.id,
            department_id=req.department_id,
            assigned_engineer_id=current_user.id,
            diagnostic_log_id=diag_log.id,
            order_number=order_num,
            order_date=datetime.utcnow(),
            status="NEW",
            total_cost=0.0,
            work_summary=f"Автоматически сформированный заказ по результатам мобильной диагностики {diag_log.id}: {conclusion}"
        )
        item.status = "IN_DIAGNOSTICS" if action == "PREVENTIVE_MAINTENANCE" else "IN_REPAIR"
        db.add(new_order)

    await db.commit()

    return DiagnosticResultOut(
        log_id=diag_log.id,
        equipment_id=item.id,
        scanned_barcode=req.barcode,
        model_name=item.model.model_name,
        manufacturer=item.model.manufacturer.name,
        category=item.model.category.name,
        observed_symptoms=diag_log.observed_symptoms,
        matched_malfunctions=matched_list,
        diagnostic_conclusion=conclusion,
        recommended_action=action,
        auto_created_order_number=order_num
    )

