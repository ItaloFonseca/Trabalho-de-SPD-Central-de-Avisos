from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ClassGroup, Enrollment, TeachingAssignment, User
from app.security import hash_password


DEMO_PASSWORD = "SPD2026!"


def seed_demo_data(db: Session) -> None:
    if db.scalar(select(User.id).limit(1)) is not None:
        return

    secretaria = User(
        name="Secretaria AcadÃªmica",
        email="secretaria@example.com",
        password_hash=hash_password(DEMO_PASSWORD),
        role="secretaria",
    )
    professor_a = User(
        name="Professora Ana",
        email="professora@example.com",
        password_hash=hash_password(DEMO_PASSWORD),
        role="professor",
    )
    aluno_a = User(
        name="Alice Silva",
        email="aluna@example.com",
        password_hash=hash_password(DEMO_PASSWORD),
        role="aluno",
    )
    turma_a = ClassGroup(code="SPD-01", name="Sistemas Paralelos e DistribuÃ­dos - Turma 01")
    db.add_all([secretaria, professor_a, aluno_a, turma_a])
    db.flush()
    db.add_all(
        [
            TeachingAssignment(teacher=professor_a, class_group=turma_a),
            Enrollment(student=aluno_a, class_group=turma_a),
        ]
    )
    db.commit()

