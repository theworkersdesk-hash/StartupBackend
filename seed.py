import asyncio
import uuid
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker

from app.models import Base, Founder, Investor, Admin, FounderIdentity, IdType, Submission, SubmissionState, PublishTier
from app.config import settings
from app.auth_utils import get_password_hash

async def init_db():
    engine = create_async_engine(
        settings.postgres_url,
        echo=True,
    )

    async with engine.begin() as conn:
        print("Creating tables...")
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
        print("Tables created.")

    async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with async_session() as session:
        # Create an admin user
        admin = Admin(
            id=uuid.uuid4(),
            username="admin",
            email="admin@undiscovered.com",
            password_hash=get_password_hash("password123"),
            name="Super Admin",
        )
        
        # Create an investor user
        investor = Investor(
            id=uuid.uuid4(),
            username="vikram_n",
            email="investor@venture.com",
            password_hash=get_password_hash("password123"),
            name="Vikram Nair",
            firm="Bharat Ventures",
            is_approved="ACTIVE",
        )

        # Create an unapproved investor
        investor_pending = Investor(
            id=uuid.uuid4(),
            username="nidhi_s",
            email="pending@venture.com",
            password_hash=get_password_hash("password123"),
            name="Nidhi Sharma",
            firm="Kalaari Capital",
            is_approved="PENDING",
        )
        
        # Create a founder
        founder = Founder(
            id=uuid.uuid4(),
            username="priya_v",
            email="founder@neurafi.com",
            password_hash=get_password_hash("password123"),
            name="Priya Venkataraman",
        )
        
        session.add_all([admin, investor, investor_pending, founder])
        await session.commit()
        
        # Create a founder identity
        identity = FounderIdentity(
            id=uuid.uuid4(),
            founder_id=founder.id,
            id_type=IdType.DPIIT,
            id_value="IN-BLR-2023-001847",
        )
        session.add(identity)
        await session.commit()
        
        # Create a submission for the founder
        sub = Submission(
            id=uuid.uuid4(),
            founder_id=founder.id,
            identity_id=identity.id,
            state=SubmissionState.COMPLETE,
            published_tier=PublishTier.FRONTIER,
        )
        session.add(sub)
        await session.commit()
        
        # We need a submission in KYC queue (e.g. VALIDATING)
        founder2 = Founder(
            id=uuid.uuid4(),
            username="ravi_s",
            email="founder2@queue.com",
            password_hash=get_password_hash("password123"),
            name="Ravi Shankar",
        )
        session.add(founder2)
        await session.commit()

        identity2 = FounderIdentity(
            id=uuid.uuid4(),
            founder_id=founder2.id,
            id_type=IdType.GSTIN,
            id_value="27AABCU9603R1ZM",
        )
        session.add(identity2)
        await session.commit()

        sub_kyc = Submission(
            id=uuid.uuid4(),
            founder_id=founder2.id,
            identity_id=identity2.id,
            state=SubmissionState.VALIDATING,
        )
        session.add(sub_kyc)
        await session.commit()

        print(f"Admin credentials: username 'admin', password 'password123'")
        print(f"Investor credentials: username 'vikram_n', password 'password123'")
        print(f"Founder credentials: username 'priya_v', password 'password123'")

if __name__ == "__main__":
    asyncio.run(init_db())
