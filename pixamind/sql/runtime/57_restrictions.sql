-- Pixamind runtime: accounts the witnesses restrict (Pixa chain hardfork 32).
--
-- 17 of the 21 counting witnesses can restrict an account: on the `transfer` blacklist it cannot move
-- value out, on the `vote` blacklist it cannot vote. The chain reports each change with a virtual
-- operation, account_restriction_changed_operation (id 96):
--
--   {account, blacklist: "transfer" | "vote", restricted: true | false}
--
--   pixamind_api.get_account_restrictions   up to 100 accounts: restricted now or not, and since when
--   pixamind_api.list_restrictions          every account restricted now, by name
--
-- Which witnesses name an account, and how many, is state of the node that no operation reports: ask
-- database_api.find_account_restrictions.

-- Record the changes of blocks [_first, _last]. Replaces what the range held, so running it twice
-- (crash recovery, micro-fork, repair by hand) changes nothing. Returns the number of changes.
CREATE OR REPLACE FUNCTION pixamind.process_restrictions(_first INT, _last INT)
RETURNS INT LANGUAGE plpgsql VOLATILE AS
$$
DECLARE
  _count INT;
BEGIN
  DELETE FROM pixamind.restriction_events WHERE block_num BETWEEN _first AND _last;

  INSERT INTO pixamind.restriction_events (op_id, block_num, created_at, account, blacklist, restricted)
  SELECT ho.id, ho.block_num, b.created_at, ho.body_value->>'account', ho.body_value->>'blacklist',
         (ho.body_value->>'restricted')::BOOLEAN
  FROM hivemind_app.operations_view ho
  JOIN hivemind_app.blocks_view b ON b.num = ho.block_num
  WHERE ho.op_type_id = 96 AND ho.block_num BETWEEN _first AND _last;
  GET DIAGNOSTICS _count = ROW_COUNT;
  RETURN _count;
END
$$;

-- The last block up to which every change is recorded. A setting, written with each batch.
CREATE OR REPLACE FUNCTION pixamind.restrictions_through()
RETURNS INT LANGUAGE sql STABLE AS
$$ SELECT pixamind.get_setting('restrictions_through', '0')::INT $$;

-- What a batch records: its own blocks and, before them, every block indexed without restrictions since
-- the last one recorded: by a version that did not know them, with --pixamind-restrictions off, or by a
-- batch that failed. A single missed change would leave a wrong answer for good.
CREATE OR REPLACE FUNCTION pixamind.index_restrictions(_first INT, _last INT)
RETURNS INT LANGUAGE plpgsql VOLATILE AS
$$
DECLARE
  _missing INT := pixamind.restrictions_through() + 1;
  _held INT;
  _count INT;
BEGIN
  IF _missing < _first THEN
    SELECT min(num) INTO _held FROM hivemind_app.blocks_view;
    IF _held > _missing THEN
      RAISE WARNING 'pixamind: PAF does not hold blocks %..%: a restriction that starts or ends in them is not known',
        _missing, _held - 1;
    END IF;
  END IF;
  _count := pixamind.process_restrictions(LEAST(_first, _missing), _last);
  PERFORM pixamind.set_setting('restrictions_through', _last::TEXT);
  RETURN _count;
END
$$;

-- The restrictions in force: the last change of an account and a blacklist, when it is a start.
CREATE OR REPLACE FUNCTION pixamind.current_restrictions(_accounts TEXT[] DEFAULT NULL)
RETURNS SETOF pixamind.restriction_events LANGUAGE sql STABLE AS
$$
  SELECT s.*
  FROM (
    SELECT DISTINCT ON (e.account, e.blacklist) e.*
    FROM pixamind.restriction_events e
    WHERE _accounts IS NULL OR e.account = ANY(_accounts)
    ORDER BY e.account, e.blacklist, e.op_id DESC
  ) s
  WHERE s.restricted
$$;

-- An account as the API shows it. The two flags have the names of the fields of database_api.
CREATE OR REPLACE FUNCTION pixamind.restriction_object(_account TEXT, _restrictions JSONB)
RETURNS JSONB LANGUAGE sql IMMUTABLE AS
$$
  SELECT jsonb_build_object(
    'account', _account,
    'transfer_restricted', COALESCE(_restrictions, '[]'::JSONB) @> '[{"blacklist": "transfer"}]'::JSONB,
    'vote_restricted', COALESCE(_restrictions, '[]'::JSONB) @> '[{"blacklist": "vote"}]'::JSONB,
    'restrictions', COALESCE(_restrictions, '[]'::JSONB))
$$;

-- Whether this node knows the restrictions at the block the API is at (features.restrictions of get_info).
CREATE OR REPLACE FUNCTION pixamind.restrictions_ready()
RETURNS BOOLEAN LANGUAGE sql STABLE AS
$$
  SELECT pixamind.get_setting('restrictions', 'false') = 'true' AND pixamind.restrictions_through()
    >= COALESCE((SELECT current_block_num FROM hafd.contexts WHERE name = 'hivemind_app'), 0)
$$;

-- A node that does not know must not answer "not restricted".
CREATE OR REPLACE FUNCTION pixamind.require_restrictions()
RETURNS VOID LANGUAGE plpgsql STABLE AS
$$
BEGIN
  IF pixamind.get_setting('restrictions', 'false') <> 'true' THEN
    PERFORM pixamind.raise_error(-32000, 'account restrictions are not indexed on this node (see --pixamind-restrictions)');
  END IF;
  IF NOT pixamind.restrictions_ready() THEN
    PERFORM pixamind.raise_error(-32000, format('account restrictions are indexed up to block %s only, try again later',
      pixamind.restrictions_through()));
  END IF;
END
$$;

CREATE OR REPLACE FUNCTION pixamind.api_get_account_restrictions(_params JSONB)
RETURNS JSONB LANGUAGE plpgsql STABLE AS
$$
DECLARE
  _names TEXT[];
BEGIN
  PERFORM pixamind.require_restrictions();
  _params := hivemind_postgrest_utilities.validate_json_arguments(_params, '{"accounts": "array"}', 1, NULL);
  PERFORM hivemind_postgrest_utilities.parse_argument_from_json(_params, 'accounts', True);  -- refuses a call without it
  SELECT array_agg(a.value ORDER BY a.ord) INTO _names
  FROM jsonb_array_elements_text(_params->'accounts') WITH ORDINALITY AS a(value, ord);
  IF _names IS NULL THEN
    RETURN '[]'::JSONB;
  END IF;
  IF cardinality(_names) > 100 THEN
    PERFORM hivemind_postgrest_utilities.raise_parameter_validation_exception('at most 100 accounts');
  END IF;
  PERFORM hivemind_postgrest_utilities.valid_accounts(_names);

  RETURN (
    WITH in_force AS (
      SELECT r.account, jsonb_agg(jsonb_build_object(
               'blacklist', r.blacklist, 'since_block', r.block_num,
               'since', to_char(r.created_at, 'YYYY-MM-DD"T"HH24:MI:SS')) ORDER BY r.blacklist) AS restrictions
      FROM pixamind.current_restrictions(_names) r
      GROUP BY r.account
    )
    SELECT jsonb_agg(pixamind.restriction_object(n.name, f.restrictions) ORDER BY n.ord)
    FROM unnest(_names) WITH ORDINALITY AS n(name, ord)
    LEFT JOIN in_force f ON f.account = n.name
  );
END
$$;

CREATE OR REPLACE FUNCTION pixamind.api_list_restrictions(_params JSONB)
RETURNS JSONB LANGUAGE plpgsql STABLE AS
$$
DECLARE
  _blacklist TEXT;
  _start TEXT;
  _limit INT;
BEGIN
  PERFORM pixamind.require_restrictions();
  _params := hivemind_postgrest_utilities.validate_json_arguments(_params,
    '{"blacklist": "string", "start": "string", "limit": "number"}', 0, NULL);
  _blacklist := NULLIF(hivemind_postgrest_utilities.parse_argument_from_json(_params, 'blacklist', False), '');
  IF _blacklist NOT IN ('transfer', 'vote') THEN
    PERFORM hivemind_postgrest_utilities.raise_parameter_validation_exception('blacklist must be transfer or vote');
  END IF;
  _start := hivemind_postgrest_utilities.valid_account(hivemind_postgrest_utilities.parse_argument_from_json(_params, 'start', False), True);
  _limit := hivemind_postgrest_utilities.valid_number(
    hivemind_postgrest_utilities.parse_integer_argument_from_json(_params, 'limit', False), 100, 1, 1000, 'limit');

  RETURN COALESCE((
    SELECT jsonb_agg(pixamind.restriction_object(p.account, p.restrictions) ORDER BY p.account)
    FROM (
      SELECT r.account::TEXT COLLATE "C" AS account, jsonb_agg(jsonb_build_object(
               'blacklist', r.blacklist, 'since_block', r.block_num,
               'since', to_char(r.created_at, 'YYYY-MM-DD"T"HH24:MI:SS')) ORDER BY r.blacklist) AS restrictions
      FROM pixamind.current_restrictions() r
      WHERE COALESCE(_start, '') = '' OR r.account > _start
      GROUP BY r.account
      -- an account on both blacklists shows both, whichever one was asked for
      HAVING _blacklist IS NULL OR bool_or(r.blacklist = _blacklist)
      ORDER BY 1
      LIMIT _limit
    ) p
  ), '[]'::JSONB);
END
$$;
