-- Disposable drill fixture, NOT a production migration or full Supabase schema.
-- Mirrors the household/member/inventory linkage and private image_ref pattern.
CREATE TABLE public.alembic_version (
  version_num varchar(32) NOT NULL PRIMARY KEY
);
INSERT INTO public.alembic_version VALUES ('synthetic_fixture_1');

CREATE TABLE public.households (
  id uuid PRIMARY KEY,
  name text NOT NULL
);
CREATE TABLE public.household_members (
  household_id uuid NOT NULL REFERENCES public.households(id),
  user_id uuid NOT NULL,
  PRIMARY KEY (household_id, user_id)
);
CREATE TABLE public.inventory_items (
  id uuid PRIMARY KEY,
  household_id uuid NOT NULL REFERENCES public.households(id),
  item_name text NOT NULL,
  image_ref text
);

INSERT INTO public.households(id, name) VALUES
 ('11111111-1111-4111-8111-111111111111','Fixture kitchen A'),
 ('22222222-2222-4222-8222-222222222222','Fixture kitchen B');
INSERT INTO public.household_members(household_id,user_id) VALUES
 ('11111111-1111-4111-8111-111111111111','aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'),
 ('22222222-2222-4222-8222-222222222222','bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb');

INSERT INTO public.inventory_items(id,household_id,item_name,image_ref) VALUES
 ('33333333-3333-4333-8333-333333333333',
  '11111111-1111-4111-8111-111111111111','Apple',
  '11111111-1111-4111-8111-111111111111/33333333-3333-4333-8333-333333333333/photo.png'),
 ('44444444-4444-4444-8444-444444444444',
  '11111111-1111-4111-8111-111111111111','Bread',NULL),
 ('55555555-5555-4555-8555-555555555555',
  '22222222-2222-4222-8222-222222222222','Milk',
  '22222222-2222-4222-8222-222222222222/55555555-5555-4555-8555-555555555555/photo.png');

-- This exercises tenant filtering behavior in plain PostgreSQL. It is NOT a
-- substitute for validating the deployed Supabase auth.uid() storage policies.
GRANT USAGE ON SCHEMA public TO recovery_reader;
GRANT SELECT ON public.household_members, public.inventory_items TO recovery_reader;
ALTER TABLE public.household_members ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.inventory_items ENABLE ROW LEVEL SECURITY;

CREATE POLICY rehearsal_self_membership ON public.household_members
 FOR SELECT TO recovery_reader
 USING (user_id::text = current_setting('app.user_id', true));

CREATE POLICY rehearsal_member_inventory ON public.inventory_items
 FOR SELECT TO recovery_reader
 USING (EXISTS (
   SELECT 1 FROM public.household_members AS m
   WHERE m.household_id = inventory_items.household_id
     AND m.user_id::text = current_setting('app.user_id', true)
 ));
